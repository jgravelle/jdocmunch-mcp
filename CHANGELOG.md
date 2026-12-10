# Changelog

## [Unreleased]

## [1.153.2] - 2026-12-10 - a model that refuses temperature or runs out of room still gets summaries

### Fixed - a summarizer model that refuses `temperature` gets its summaries anyway (#240)

Pointed at a model that refuses `temperature`, such as Claude Haiku 5.5, the summarizer produced no AI summaries. Both the Anthropic and the OpenAI-compatible paths sent `temperature=0.0`, the model refused it, and every batch fell back to the section title. Nothing reached the log, because the batch loop caught the error and recorded none.

Now a request refused because of `temperature` (read from the server's error message, never from a body that may echo the documents) is retried once without it. Only when that retry succeeds is the model sent none for the rest of the process. Any other failure is not retried, and every failed batch is logged as a warning with its error. **The default temperature is unchanged**: 0 is still sent to every model that accepts it. `JDOCMUNCH_SUMMARIZER_TEMPERATURE` sets the value, and `null` never sends one. `JDOCMUNCH_SUMMARIZER_EXTRA_BODY` (a JSON object) adds request fields on both paths. The OpenAI-compatible token limit is chosen by endpoint: `max_completion_tokens` for OpenAI's API and Azure OpenAI, whose reasoning models reject `max_tokens`, and `max_tokens` everywhere else. Naming `max_completion_tokens` in the extra body stops `max_tokens` being sent. This mirrors jcodemunch-mcp 1.108.534.

### Fixed - a summary cut off at the output limit is retried, never kept (#240)

With a thinking model, the output budget could run out mid-answer. Nothing read why a response stopped, so the last line of a cut-off answer was kept as a summary, cut mid-sentence, and the sections after it fell back to the title with no warning. Now an answer cut at the output limit is retried once with room to finish: twice the budget, and thinking turned off where the endpoint is Anthropic's. A token limit or `thinking` setting in the extra body is the user's and is left alone. When the retry finishes, the model is sent that way for the rest of the process, so a thinking model costs two requests once, not on every batch. When the retry is refused or is cut off too, later batches for that model are not retried; a rate limit, a server error or a timeout does not count. A batch still cut off drops its partial last line, and the run ends with a warning that counts those batches. A model whose answers finish costs exactly the one request it did before. The native Anthropic path now reads text from the blocks whose type is `text`, so a leading thinking block is not taken as the answer. Gemini sends no output limit and is not retried, but an answer it reports as cut at `MAX_TOKENS` drops its partial line. Reported by @BaGRoS.

## [1.153.1] - 2026-12-06 - preparation keeps only the vectors it needs

### Changed - retain requested embedding vectors during preparation (#234)

Embedding preparation previously retained every cached vector in memory. It now
keeps in memory only the vectors requested by the current sections while still
scanning every row and recording all stored keys. This selection does not prune
the stored sidecar. Later duplicate rows keep precedence, and legacy migration
still loads the complete sidecar. The storage format and publication behavior are unchanged. Reported and fixed by @mmashwani.

## [1.153.0] - 2026-12-05 - refreshes keep the corpus they were given

All six changes in this release were reported and written by @mmashwani.

### Fixed - automatic refresh honors ignored directory ancestors (#224)

The watcher and PostToolUse refresh checked only the changed file against `.gitignore` and stored ignore patterns. With a rule such as `/_generated/*`, `_generated/run/reference.md` could be indexed even though full discovery skips its parent directory. Automatic refresh now checks directory ancestors as well as the changed file, so it prunes the same ignored directories as full discovery. A re-included directory can admit its descendants, but an ignored ancestor above it remains a barrier. Explicit-path indexing is unchanged. Reported and fixed by @mmashwani.

### Fixed - omitted-name refreshes retain named corpus exclusions (#226)

An omitted-name refresh of a tree indexed under a custom name with ignore patterns could create a second, wider index under the folder name. The refresh now recovers the stored patterns before discovery and reuses the established handle when its shape matches. Patternless shaped indexes, including follow-symlinks-only and older indexes, do not block a separate plain request; stored-pattern settings mismatches still refuse. Reported and fixed by @mmashwani.

### Fixed - full refreshes compact embedding vectors (#225)

A full-tree refresh that removed documents left their vectors in the embedding sidecar, so the sidecar did not shrink until a full rebuild. Eligible full-tree refreshes now compact the sidecar to live section keys; incomplete discovery or parsing does not authorize pruning. Local discovery now reports unreadable directories in `skip_counts.walk_error` and sets `coverage_complete: false`, instead of skipping them silently. `index_repo` and `index_file` responses can now carry `sidecars_skipped`. Reported and fixed by @mmashwani.

### Fixed - authored anchor references use consistent case matching (#232)

An Org heading with `CUSTOM_ID: Install` was readable by its returned section ID but not as `notes.org#Install`, because the reference was case-folded and the stored Org anchor was not. Authored anchors now use the same case-insensitive lookup and duplicate grouping across formats, while keeping their authored spelling and stored section ID. Case-equivalent anchors in one document are disclosed together, in document order, and index diagnostics show the first heading's authored spelling. Duplicate-anchor advice now applies to every supported format. Reported and fixed by @mmashwani.

### Changed - batch section help identifies authored anchors (#230)

The `section_ids` help for `get_sections`, `get_section_excerpts`, and `get_section_summaries` offered `doc.md#anchor` without identifying the required author-written explicit anchor. It now gives Markdown `{#id}` and Org `CUSTOM_ID` as examples and names `get_toc`, `search_sections`, and `get_document_outline` as sources of section IDs for ordinary headings. Retrieval behavior is unchanged. Reported and fixed by @mmashwani.

### Changed - concurrent reads share one cold document index load (#236)

When a refresh and a document listing requested the same cold index together, each decoded it separately. They now share one complete load. Other index keys load independently. Waiters retry after a rejected load and recheck the existing path/mtime cache key before reuse. Cache expiry settings, retention limits and response formats keep their existing behavior. Reported and fixed by @mmashwani.

## [1.152.0] - 2026-11-30 - an idle index can be released on a timer

### Added - `JDOCMUNCH_INDEX_CACHE_TTL` releases an idle index with no further call (#221)

The server keeps up to 8 parsed indexes between calls, bounded by count and
by `JDOCMUNCH_INDEX_CACHE_MAX_BYTES`. Neither bound frees an index that is
only idle, so a server left connected after one session kept its last index
until it exited, and the byte cap keeps one oversized index on purpose. With
`JDOCMUNCH_INDEX_CACHE_TTL` set to a positive number of seconds, an index no
call has used for that long is dropped, and the next call that needs it reads
it again. A use restarts the interval. One daemon timer thread per process
does the release, set for the earliest expiry and stopped when the cache is
empty. Unset, zero, negative or invalid values start no thread, so the
default is unchanged. One timer wait is capped at a day, because a longer
wait raises inside the thread on Windows and the timer would stop. The design
matches jcodemunch-mcp's fix for the same report. Reported, with a weakref
probe and a patch this change builds on, by @mmashwani.

## [1.151.6] - 2026-11-24 - a `paths` call keeps the walk's secret check and cap report

### Fixed - a file listed in `paths` is refused as a secret like the walk refuses it (#216)

`index_local(paths=[...])` skipped `is_secret_file` for a listed file, so it
indexed a file the folder walk refuses. A listed file now meets the secret
check on its root-relative path and is skipped with the walk's warning
(`Skipped secret file: <path>`). A listed directory now matches secret
patterns on the root-relative path too, so `paths=[".docker"]` no longer
stores `.docker/config.json`, and `paths=[".config"]` no longer stores
`.config/gh/hosts.yml`. Explicit `paths` still bypass `.gitignore`; they no
longer bypass the secret check. Reported by @rknighton.

### Fixed - a `paths` call over `max_files` reports `truncated: true` (#217)

On the `paths` route the discovered count was the already-capped number of
kept files, so a call that dropped files at `max_files` said
`truncated: false` and gave no cap warning. The count now covers every
indexable file the listed entries hold, past the cap, with overlapping
entries counted once and the same safety ceiling the walk uses. A capped
`paths` call now reports `truncated`, `discovered`, `indexed` and the
`max_files` warning, as the walk has since #15. The files kept are chosen as
before. Reported by @rknighton.

## [1.151.5] - 2026-11-23 - every paid license now covers all three jMunch tools

### Changed - every paid license now covers all three jMunch tools

Commercial licenses for jDocMunch-MCP are now sold only as suite licenses,
each covering jCodeMunch, jDocMunch and jDataMunch: Builder $99 (1
developer), Studio $449 (up to 5 developers) and Platform $2,499 (org-wide
internal deployment), one-time. The jDocMunch-only Builder, Studio and
Platform licenses are no longer sold. Every license already sold stays valid
on its original terms.

A new Freelance license, $9.99 one-time, covers one individual's own
freelance work and side projects with income under $10,000 in the preceding
12 months. It does not cover work for an employer. The amount paid counts
toward a Builder license. `LICENSE` carries the Freelance terms between the
non-commercial and commercial sections, the new price list, and the purchase
link `https://jcodemunch.com/descriptions.php`. The license identifier
`LicenseRef-jDocMunch-Dual-Use` is unchanged. The README licensing section
lists the same prices.

## [1.151.4] - 2026-11-23 - more credential files stay out of the index

### Fixed - more credential files stay out of the index (#211)

`is_secret_file` decides which files indexing skips as secrets. Its list
missed several common plaintext-credential files, so a folder holding one of
them could have that file's contents indexed into the doc store and returned
by search. The list now also matches, by file name, `.git-credentials`,
`*.tfstate` and `*.tfstate.backup`, `.dockercfg`, `.pgpass`, `.my.cnf`,
`.boto`, `kubeconfig` and `*.kubeconfig`. Files whose names are too generic
to skip everywhere (`credentials`, `config`, `config.json`, `hosts.yml`) are
skipped only inside their credential directory: `.aws/credentials`,
`.kube/config`, `.docker/config.json`, `.config/gh/hosts.yml` and
`.config/gcloud/application_default_credentials.json`. A document that
merely uses one of those generic names elsewhere is still indexed.
Reported and fixed by @0x5t4l1n (#211, #212).

## [1.151.3] - 2026-11-21 - the mcp SDK floor rises to 1.30.0

### Security - the mcp SDK floor rises to 1.30.0 (#209)

The `mcp` dependency was declared `>=1.10.0,<2.0.0`, so an install could
resolve to an SDK release with known advisories (one high, four medium).
1.30.0 is the first `mcp` release with those advisories fixed, and the floor
is now `>=1.30.0,<2.0.0`. The upper bound is unchanged. An environment that
already has `mcp` 1.30.0 or newer sees no change; an older one is upgraded on
the next install of this package. No tool, response key or behavior changes.

## [1.151.2] - 2026-11-18 - a watch-service probe that could not ask reads as unknown, not as stopped

### Fixed - a watch-service probe that could not ask reads as unknown, not as stopped (#206)

On Linux, `get_watch_status` asks `systemctl --user is-active` whether the
watch service runs. That needs the user's session bus. A process started
without `DBUS_SESSION_BUS_ADDRESS` or `XDG_RUNTIME_DIR` (a managed MCP host,
a cron job, an ssh shell) gets "Failed to connect to user scope bus" and a
nonzero exit. The probe compared the output with `active`, so a probe that
observed nothing published `active: false` and `installed_active: false`, and
an operator read a running watcher as stopped. Reported by @dkiaulakis.

Every service answer now carries a new `status` key: `active`, `inactive`,
`not_installed` or `unknown`, read from what the probe printed and never from
an exit code alone. When the probe could not ask, `status` is `unknown`, with
a stable `probe_error` (`no_user_bus`, `permission_denied`, `timeout` and
`probe_failed` on Linux and macOS; `probe_failed` on Windows) and the
diagnostic kept in `detail`. On systemd, a successful query for an inactive
unit is `inactive` when the unit file exists and `not_installed` when it does
not, and a unit still `activating` (an auto-restart loop) counts as
`inactive`. The probe has a 5 second timeout. On macOS, a label `launchctl`
does not know is `inactive` or `not_installed` by whether the plist exists, a
loaded job with no running process is `inactive`, and any other failure is
`unknown`. On Windows, a task the English `schtasks` text does not show as
running is read from Get-ScheduledTask's `State`, which does not depend on the
display language: a `Disabled` task is `inactive`, an unregistered one
`not_installed`, and one neither probe can read `unknown`. That probe starts
PowerShell, which took about 2.3 s on a Windows 11 box where the task is not
installed.

`get_watch_status` publishes `status` beside `installed_active`. The change is
additive: `installed_active` and every nested `active` keep their 1.x boolean
meaning, so a consumer that reads them sees exactly what it saw before. That
includes reading `false` when the state is unknown, so `installed_active` on
its own still cannot tell a stopped watcher from one the probe could not see.
Read `status` for that.

## [1.151.1] - 2026-11-16 - OCR no longer misses a late scan in a long PDF

### Fixed - OCR no longer misses a late scan in a long PDF (#203)

With `ocr=True`, only the first `ocr_max_pages` (default 50) of a PDF were
checked for a missing text layer. A PDF whose first scan sat later took the
normal conversion path, so the scan was never read, no skip was recorded, and
`coverage_complete` read true. The text-layer check now covers the whole
document, which is cheap. The cap now counts scans, as the README already
said: the first 50 scanned images are read, and the rest are skipped as
`ocr_pages_capped`, so `coverage_complete` reads false. Text past the cap is
now kept too; before, a PDF that went through OCR lost everything past it.
Thanks to @tmhtech4 for the report and a self-contained reproduction.

## [1.151.0] - 2026-11-04 - Org-mode files are indexed

### Added - Org-mode files are indexed (#199)

`.org` files are parsed natively by `parser/org_parser.py`, following Org's
own syntax rules rather than a Markdown analogy. Headlines are the section
boundaries. The TODO keyword, priority cookie, COMMENT marker, statistics
cookies and trailing tags are removed from the title before the slug is built,
so flipping TODO to DONE never changes a section id; custom keywords from
`#+TODO:` lines are honoured. Tags go to `tags`; planning lines and the
`:PROPERTIES:` drawer go to `metadata.org`, and a `CUSTOM_ID` becomes the
section anchor so `[[#custom-id]]` targets resolve. `#+BEGIN_SRC` blocks
become `code_blocks` with comma escapes undone. A headline inside a block is a
headline, as in Org. A reference is recorded only for a target the index can
check: `file:` and path targets, `#custom-id`, URLs and `#+INCLUDE:` paths.
`id:`, `*Headline`, fuzzy and command targets are not recorded. The stored
mirror is verbatim, so the PreToolUse hook treats `.org` like `.md`.

### Changed - the README states who needs a license (#201)

The README said individual developers need no license, which read as covering
paid freelance work and contradicted the line above it. It now says personal
and other non-commercial use is free, and that work use at a for-profit
company, or client or paid work, needs a license, paid once. The license terms
themselves are unchanged.

## [1.150.1] - 2026-10-23 - index names can no longer take a sidecar's file

### Fixed - an index name can no longer take another index's sidecar file (#196)

Reported by @williamblair333, with a reproduction for both outcomes. An
index's main file is `<name>.json`, so an index named `X.summary` or
`X.related` wrote its main file onto the sidecar of the index named `X`.
With `.summary` the next run failed with `Indexing failed: 'owner'`; with
`.related` it replaced X's related-sections data and reported success.

`index_local` and `index_repo` now refuse a name ending in `.summary`,
`.terms`, `.related`, `.boilerplate` or `.duplicates`, ignoring case, before
anything is read, fetched or written. The refusal says when the name came from
the folder or repository rather than from `name=`, and asks for a different
`name=`. Names ending in `.embeddings` or `.postings` stay legal, since those
sidecars are `.jsonl` files and can't collide.

An index created under such a name by an earlier version still loads,
searches and deletes as before. Re-indexing it now asks for a new name.

## [1.150.0] - 2026-10-20 - bounded memory for the watcher and the server's index cache

Both fixes come from @DreDay4u's #189, which measured them on a Linux
deployment of more than 20 indexes, the largest 90.3k sections. Their PRs
(#190, #191) couldn't merge without a signed CLA, so we wrote these from the
issue and our review notes, as our policy says. The diagnosis and the
measurements are theirs.

### Fixed - the watcher's memory no longer climbs toward its limit (#189)

Each re-index rewrites the whole index file, however few files changed, so a
batch's peak memory is the size of a full rebuild. In a long-running watcher
that memory didn't return to the system: #189 measured 1.34 GB resident after
9 hours, with a live set near zero, climbing to the service's 2 GB limit.

Each batch now runs in a short-lived child, `python -m
jdocmunch_mcp.watch_batch`, which returns the memory when it exits. The child
opens no network connection of its own, starts no console window on Windows,
and reports an error result back. The watcher no longer logs "re-indexed N
file(s)" over a batch that failed (a detail #189's PR got right).
`JDOCMUNCH_WATCH_INPROCESS=1` restores the old in-process path.

The cost is a fresh start per batch. On one Windows PC, a one-file batch took
0.3 s in-process, 0.55 s in a child and 1.7 s in a child with FastEmbed on,
because the model loads each time. The FastEmbed figure comes with a control:
the child reported 41 sections embedded. sentence-transformers wasn't
measured. The README's "Background behavior" section lists the child.

The watcher also reads an index's stored ignore patterns from its small
summary file instead of parsing the whole index on every batch. #189 found
that parse, and it also left a full index in the watcher's cache. An older
summary without the patterns falls back to the index file.

### Changed - the server's index cache has a byte budget (#189)

The process-wide cache kept up to 8 parsed indexes, whatever their size. A
parsed index takes 2.5 to 3.1 times its file's size (our measurement on five
real indexes, 0.5 MB to 111.6 MB; #189 measured 2.52 and 2.84 times on Linux),
so 8 large ones could hold more than a gigabyte. Each entry now carries an
estimate (3 times its file size, from one `stat`), and the least recently used
entries leave once the total passes `JDOCMUNCH_INDEX_CACHE_MAX_BYTES`
(default 512 MiB, read on each insert). A single index larger than the budget
is still kept, so it doesn't re-read on every call. `0` or less turns the byte
budget off; the 8-entry bound stays. The total is summed from the entries
actually cached, so a direct `clear()` or two threads inserting at once can't
skew it.

A large index may now be re-read more often in a server that switches between
several of them. Raise the variable if that shows up as latency.

## [1.149.0] - 2026-10-19 - an optional, local reader for scanned PDFs

### Added - the `[ocr]` extra reads scanned PDFs with an engine already on the machine

1.148.1 started naming a scanned PDF instead of indexing it empty. This
release can read one, when the user wants it to. `pip install
"jdocmunch-mcp[ocr]"` adds the Python bindings only. The engine is Tesseract,
if the user installed it (found through `JDOCMUNCH_TESSERACT_PATH`, `PATH`, or
its default install folders), or Windows' built-in OCR. jDocMunch installs and
downloads nothing: no engine, no language pack, no model.

**Two keys, so an agent can't turn it on alone.** OCR runs only when the user
set `JDOCMUNCH_OCR=1` in config AND the call passed `ocr=true` (CLI:
`--ocr`). A call that asks without the config key gets a warning saying so and
no OCR. The response's new `ocr` block states whether OCR was requested,
enabled and used, and which engine read how much. The choice is stored on the
index (`ocr_requested`), so a refresh, `index_file` or the watcher reuses it;
`ocr=false` turns it off, and the scans go back to `no_extractable_text`.

**Every OCR section says where it came from.** Sections carry
`text_source: "ocr"`, `ocr_engine`, `ocr_pages` and, with Tesseract,
`ocr_confidence`. Each new field is omitted when empty. The document opens
with a visible note that its text came from OCR and that tables and forms may
come out scrambled, and the response carries the same warning. Any part of a
PDF with its own text layer keeps it. OCR sections earn no token-savings
credit: an agent could not have read the image they replace.
`search_sections` reports how many results came from OCR in
`_meta.ocr_results`.

**Budgets.** An MCP call gives OCR 60 seconds (`ocr_budget_seconds`), shared
by every document. A document that can't finish is skipped as
`ocr_budget_exhausted`, what it read so far is cached, and the next call
carries on. Measured here, Tesseract needed 3.4 s per image and a 20-image
scan took 69 s, so a long scan may need two calls; the CLI
(`index-local --ocr`) has no budget. The first 50 scanned images of a
document are read (`ocr_max_pages`); the rest are reported as
`ocr_pages_capped`. Both new skip reasons are actionable.

**How the shipping bar was set, including where it moved.** The design was
judged against six conditions, written before any code. Two of them tripped
and were reported to the maintainer before the work went on:

- **Accuracy.** The bar was mean word recall of at least 0.95 and CER of at
  most 0.05 on round 3's 8 printed-prose scans. Tesseract 5.4 scored 0.9489,
  with CER 0.069 and 0.116 on the two scans that hold black-letter and Saxon
  type specimens; Windows OCR scored 0.9396. **The bar was moved after seeing
  that data, with the maintainer's approval on 2026-10-19,** to the 6 prose
  scans without type specimens. There Tesseract scores 0.9744 (CER 0.020) and
  Windows OCR 0.9709 (0.020). The README says plainly that decorative and
  black-letter type isn't read.
- **A table detector.** It was pre-registered, tuned on a separate synthetic
  set, frozen, and then tested once on the real scans. It missed one of 3
  forms and flagged one of 9 prose scans, with both engines. On 2026-10-19
  the maintainer chose to ship without it: every OCR'd document gets the "may
  come out scrambled" note instead of a flag per image, and there is no
  ranking down-weight.

`scripts/ocr_regression/` is a manual pre-release check, kept out of the
distribution. It fetches the 12 public-domain scans at run time, refuses any
whose hash differs, scores them against pinned Wikisource revisions, and fails
below the bar.

## [1.148.1] - 2026-10-18 - a scanned PDF is reported, not indexed empty

### Fixed - a scanned PDF is named and left out, never indexed as an empty document (#188)

Measured with a synthetic image-only PDF: markitdown converts a PDF with no
text layer to an empty string without an error, and `index_local` then listed
it under `files`, kept `coverage_complete: true`, gave no warning, and stored
one empty section titled with the file name. A search for its contents found
nothing, and nothing said why.

An office document whose converted text holds no letter or digit is now left
out of the index. It is counted under a new skip reason,
`no_extractable_text`, which is actionable: the path is listed in
`skipped_paths` and `coverage_complete` reads `false`. A warning names the
file and says jDocMunch does not run OCR. `index_file` skips such a file with
the same reason. A scan an older version stored as an empty document is
removed on the next refresh. A PDF with any text layer is unchanged. An
optional, local OCR extra is a separate proposal and is not part of this
release.

## [1.148.0] - 2026-10-17 - searches earn no savings credit, a CLI route for huge folders, a FastEmbed repair

### Changed - a search earns no savings credit, so your savings figures drop (#181)

⚠ **`total_tokens_saved`, `cost_avoided` and this server's share of the
anonymous community total will grow more slowly from this release.** The drop
is credit `search_sections` never earned, not anything it stopped doing.
Totals already recorded are not rewritten.

`search_sections` credited the whole size of every document holding a returned
section, minus the response. Its answer is a ranked list of section summaries,
and an agent without this server would not have read every one of those
documents to get it. When the agent then opened a section, `get_section`
credited the same document again. Under the maintainer's ruling (2026-10-17,
the suite-wide rule from jcodemunch-mcp's ledger row L-180), a search now
reports `tokens_saved: 0` and adds nothing to the running or shared total until
a measurement supports a number. Opening a section keeps its credit:
`get_section`, `get_sections`, `get_section_context` and the excerpt tools are
unchanged. `search_titles`, `lookup_term` and `list_terms` never credited
anything.

Every response that reports savings now carries `savings_basis: "modeled"`, and
so does `get_session_stats`. The figures were always a model, the bytes of the
documents an agent would otherwise have read minus the bytes it was served,
and the 1.x keys can't be renamed to say so.

### Changed - the content mirror resolves its root once per save (#182)

`save_index` and `incremental_save` resolved the content root again for every
document they wrote, and called `mkdir` once per document. The root is now
resolved once per save and each parent directory is created once. Every
document's own path is still resolved, because that resolve is the escape
check. On a 9,759-file, 271,585-section corpus the path checks fell from 5.4 s
to 3.5 s of a 67 s full index. The bytes written are unchanged.

### Changed - a slow or capped `index_local` call now names the CLI command, and `index-local` takes `--max-files` (#183, #185)

After #180, a full index of 10,000 files (271,585 sections) still took 67 s
on one Windows machine without embeddings, and sentence-transformers
embeddings added about 3 minutes. No tuning fits that inside an MCP client's
tool timeout, so a folder of tens of thousands of files belongs on the CLI:
`jdocmunch-mcp index-local --path <dir>` runs the same indexing with no
timeout and writes to the store the server reads.

`index_local` now says so at the two points where a caller can act on it.
When a call takes longer than 30 seconds (`LONG_RUN_HINT_SECONDS`), the
response's `warnings` carry the exact command for that folder, with `--name`
when the call named one. When the `max_files` cap is hit, the existing
warning adds the same command with `--max-files` set to the number of files
discovered. Both are warning strings only; no response key was added or
changed. `index-local` gains `--max-files N`, the CLI form of the tool's
`max_files`: before it, the CLI always stopped at 10,000 files, so the route
this entry points at could not finish the folders it is meant for. The README has a
new "Very large folders" section, and the tool description points at the CLI.

### Fixed - `semantic_search: true` no longer hides an embedding provider that failed, and `init` repairs a broken FastEmbed model (#184)

Found while profiling large folders. This machine's FastEmbed model cache lives
in the temp directory, and something had emptied it. The provider factory
raised, a bare `except` turned that into "no provider", every section was
indexed with BM25 only, and `index_local` still answered
`"semantic_search": true` with zero vectors written. The #107 coverage
disclosure stays quiet when there is no embeddings file, so nothing in the
response contradicted it.

`semantic_search` keeps its 1.x meaning, "a provider is configured". When that
provider failed to load, or its embed pass raised, the response now also
carries `embedding_provider_error` (the reason, cut to 300 characters) and a
warning saying search is lexical. That applies to the full, incremental and
no-change paths, and to `index_repo` through the shared coverage helper. The
failure is logged once per distinct reason, and a later success clears it.

For FastEmbed, the warning names the repair. `init` now checks the model from
local files only (`local_files_only`, no download) instead of printing
"Semantic search: on" whenever the package is installed. When the model won't
load, `init` reports why and offers a repair with the install's consent rule:
a yes at the prompt or `--with-embeddings`, never `--yes`. The repair, like a
fresh install, downloads the model (87 MB, once) into
`~/.cache/jdocmunch-mcp/fastembed`, outside the temp directory
(`JDOCMUNCH_FASTEMBED_CACHE` overrides it). The server loads from that folder
only once the model is there, so an install whose temp-dir copy works is never
re-downloaded. FastEmbed's own `FASTEMBED_CACHE_PATH` still wins. This follows
the maintainer's ruling of 2026-10-17: report the missing model, repair it on
request, no silent download.

## [1.147.1] - 2026-10-16 - a faster folder walk, and a server that starts with a damaged dist-info

### Fixed - `index_local` no longer stats and resolves files it will never read (#180)

Found while dogfooding: `index_local` on a folder of cloned corpora and
virtualenvs (about 128,000 files) timed out in the MCP client three times.

The walk ran its filesystem checks on every file before asking whether any
parser reads it: two `is_symlink()` calls, two `resolve()` calls (the file and,
again, the already-resolved root) and up to 50 `fnmatch` calls for secret
names. On Windows each `resolve()` opens a handle, and 107,000 of those files
were source files and binaries no parser touches. Discovery on that
folder went from 80.5 s to 18.5 s and found the same 20,816 files.

What changed:

- A file whose extension no parser or office converter reads is counted as
  `unsupported_extension` before any filesystem check. Doc and office
  candidates still meet every check in the original order.
- One `is_symlink()` per file, and the walk passes its resolved root to
  `validate_path(..., root_is_resolved=True)`. The file itself is still
  resolved on every call.
- `is_secret_file` matches one compiled alternation of `SECRET_PATTERNS`
  instead of looping `fnmatch`. A test compares its verdict with the old loop.

⚠ One attribution change, for files that could never be indexed: a non-doc
file that is also a symlink, a secret name or outside the root is now counted
as `unsupported_extension`, and no longer adds a "Skipped secret file" warning.
On the folder above that removed 27 warnings, all for `.pem`, `.env`-style and
key files. None of those reasons is actionable, so `coverage_complete` cannot
change. A doc-extension secret such as `secrets.md` still warns.

⚠ Not fixed here: on the same folder a full index of 10,000 files and 271,585
sections still spent about 76 s in `save_index` (measured under a profiler), and embedding that many
sections takes far longer. Those are separate costs.

### Fixed - a damaged dist-info no longer stops the server from starting (#178)

Reported by [@outoftheblue9](https://github.com/outoftheblue9) while working on #175.

`__version__` caught only `PackageNotFoundError`. A `METADATA` file that is not
valid UTF-8 makes `importlib.metadata.version` raise `UnicodeDecodeError`, and
`server.py` reads `__version__` at import, so the server failed to import at
all. Any other lookup failure now reads as `"unknown"`, the value an uninstalled
source tree already reports, and is logged at debug level. The runtime check
from #175 reads the same failure as "no installed version", so the two readers
agree and no drift is reported between them.

## [1.147.0] - 2026-10-15 - paged TOC tools, explicit heading ids, a superseded-code disclosure

### Changed - `get_toc`, `get_toc_tree` and `list_docs` are paged, and refuse a megabyte answer (#176)

All three answered with the whole index in one response. Measured on a
synthetic index of 3,000 documents and 36,000 sections: `get_toc` returned
14,029,726 bytes, `get_toc_tree` 7,232,682 and `list_docs` 381,193. An agent
pays for that in context, and the jcodemunch side found the same shape at
15.9 MB on a real docs-heavy repository.

**Paging.** `limit` and `offset` on all three, and `path_glob` on `list_docs`,
which had no way to narrow at all. `get_toc` pages by section; `get_toc_tree`
and `list_docs` page by document, so a document's tree is never split. Every
response, paged or not, carries `<unit>_total`, `<unit>_truncated` and
`next_offset`. They are always present because a disclosure key that appears
only when it fires can't be told apart from one that was never computed.

**A ceiling, `JDOCMUNCH_RESPONSE_MAX_BYTES`, default 1 MiB.** Over it the call
is refused with `narrow_with`, `response_bytes`, the item total and a
`suggested_limit`. A retry at that limit fits: on 12,000 sections the
3,580,802-byte refusal suggested 2,811, and the retry came back at 838,489
bytes. ⚠ **It refuses, it never truncates.** A shortened list that nobody
asked to shorten reads as the whole index. jcodemunch refuses for the same
reason.

⚠ **This changes a default on 1.x.** A call on an index large enough to cross
1 MiB used to return data and now returns an error that says how to narrow
it. jjg chose this over opt-in paging on 2026-10-15. Set
`JDOCMUNCH_RESPONSE_MAX_BYTES=0` for the previous behaviour. A value that
doesn't parse, or a negative one, keeps the default, so a typo can't remove
the bound.

`list_docs`' `total_section_count` and `total_byte_size` still describe the
whole index. `_meta.docs_with_mtime` now counts the documents returned, so it
stays comparable with `doc_count`; an unpaged call counts every document, as
before.

### Added - `{#custom-id}` on a Markdown heading is now the section's id

Contributed by [@outoftheblue9](https://github.com/outoftheblue9) (#174).

A heading may carry an explicit id, and that id becomes the section's slug:

```markdown
## Export FAILS when the cache volume is full -- the partial file is removed {#ex-cache42}
```

indexes as `...::ex-cache42#2` instead of
`...::exporting/export-fails-when-the-cache-volume-is-full-the-partial-file-is-removed#2`.
A cross-document pointer is then written `[ex](docs/exporting.md#ex-cache42)`
and survives any rewording of the heading it points at.

The syntax is Kramdown / PHP Markdown Extra / Python-Markdown `attr_list`, so
the anchors stay clickable in Jekyll, Hugo and Docusaurus, and in MkDocs when
the `attr_list` Markdown extension is enabled (MkDocs ignores `{#id}` without
it). Markdown only; no other parser sets the field.

New `Section.anchor` and `Section.alias_ids`, both persisted only when
non-empty. `DocIndex.get_section` now resolves an id, an alias id, or a
`doc.md#anchor` reference, so `get_sections`, `get_section_context` and every
other consumer inherit anchor resolution from one producer.

**An anchor is the WHOLE slug path, not a leaf under the ancestor chain.** The
prefix exists only to disambiguate same-named headings; inheriting it would put
an ancestor heading's words back into an id whose entire purpose is to stop
depending on words, so renaming the H1 would still break every pointer aimed at
the H2. Unanchored descendants inherit the anchored prefix, so anchoring one
heading stabilizes its subtree.

**An ambiguous reference returns the matches with their bodies in one call, up
to a cap.** A browser picks one because it scrolls to one place; a JSON response
has no such constraint. An id written twice yields both sections under
`sections`, alongside `anchor_ambiguous`, `anchor_scope`, `anchor_match_count`,
`anchor_candidates` and a `warning`. No follow-up call is needed to read the
second body. Bodies are returned for the first 5 matches only
(`ANCHOR_SECTIONS_CAP`), in document-path order and then in order within a
document, and the rest are never read: an id shared by 200
documents is a 200-body response otherwise. `sections_truncated` says whether
any were left out, `anchor_match_count` stays the uncapped count, and
`anchor_candidates` names the first 20 matches, including those whose bodies
were left out, so each of them is one section-id call away.

What differs between the two cases is only which match, if any, is promoted to
the singular `section` key. Within ONE document, order is author-controlled and
meaningful, so the first is promoted -- purely so an existing consumer sees the
shape it always saw. Across DOCUMENTS there is no ordering at all, so nothing is
promoted: an arbitrary pick, read by a caller that skips the warning, is the
failure this design exists to refuse. All the new keys are additive and absent
on the unambiguous path.

**Indexing reports duplicates, because that is when the author can still fix
them.** `index_local` and `doc_index_repo` responses that index or find nothing
to change carry `duplicate_anchors` (the document, the id, and the sections
that claimed it; empty when none) and a one-line `duplicate_anchor_warning`.
The list is capped at 20 entries (`DUPLICATE_ANCHORS_CAP`), and inside an entry
`section_ids` and `titles` are capped at 20 (`DUPLICATE_ANCHOR_IDS_CAP`).
`duplicate_anchors_total` counts every entry, `duplicate_anchors_truncated` says
whether entries were cut, each entry's `count` counts every heading that claimed
the id and its `section_ids_truncated` says whether its ids were cut; the
warning counts the full report. The top-level keys are present on a clean run
too (`[]`, `0` and `false`). The `index-file` command prints the same keys for the file it re-indexed and
nothing else. The PostToolUse hook runs that re-index in a background worker
whose output is discarded, so the warning does not reach the author there.
`index_local` responses that report an existing handle without reading its
index (worktree reuse, the legacy-reconcile report) carry no duplicate keys.
Duplicates ACROSS documents are not reported: a fragment is relative to the
document containing it, so the same id in two files is ordinary, and flagging
it would fire on every repo whose archive convention copies headings verbatim.

**`alias_ids` keeps earlier ids resolving.** A section whose id changes also
answers to its earlier ids: the id v1.146.0 built from the raw heading (it kept
a `{#id}` marker in the slug, and an unsafe marker such as `{#has space}` too)
and the id it would have with every marker removed. A real id wins over an
alias, and an index built by an earlier version and re-indexed now keeps every
id it handed out, unless another section now holds that id as its own. A
document with no marker gets no `alias_ids`.

**Every tool that takes a caller-supplied id discloses an ambiguous anchor
reference, not only `get_section`.** Resolving through the index alone would
serve the first of two duplicates in one document without saying so, and would
answer a bare `#id` shared by several documents with a plain miss. The
single-id tools are `get_section_context`, `get_section_excerpt`,
`describe_section`, `section_neighbors`, `get_section_path`,
`get_section_descendants`, `get_section_summary`, `get_section_diff`,
`get_related_sections` and `get_tutorial_path`. The batch tools are
`get_sections`, `get_section_excerpts` and `get_section_summaries`. All of them
add `anchor_ambiguous`, `anchor_scope`, `anchor_match_count`,
`anchor_candidates` (`id`, `doc_path`, `title` for each match) and a `warning`.
The candidates are capped at 20 (`ANCHOR_CANDIDATES_CAP`) in document order, with
`anchor_candidates_truncated` beside them; `anchor_match_count` is the uncapped
count and the authority. The `warning` spells out the first 5 ids and then says
`(+N more)`. A duplicate inside one document still serves the first match, so the shape is
unchanged. A reference shared across documents is an error that says it is
ambiguous and lists the candidates. The batch tools put the keys on the entry
for that id and repeat `anchor_ambiguous` and `warning` at the top level of the
response. One helper, `DocIndex.anchor_disclosure`, builds all of it. New keys
only, absent on any unambiguous reference and on any stored section id.

**The deletion preflight and the blast radius REFUSE a duplicate inside one
document, where every other tool serves the first.** `check_section_delete_safe`
and `get_section_blast_radius` answer for one section, and a verdict on the first
of two same-named headings is a verdict on the wrong section half the time, with
nothing in the response to say so. Both now return an `error` carrying the same
keys and a `warning` that says nothing was analysed; a stored section id selects
one. Anchor references have not shipped, so no existing caller sees this, and a
stored id behaves as before. When they do resolve a reference, the response adds
`resolved_section_id` naming the stored section the answer is about.

**A reference is resolved to the stored id before any walk starts.**
`get_section_descendants`, `section_neighbors`, `describe_section`,
`get_related_sections`, `get_section_context(include_related=True)`, the
deletion preflight and the blast radius all look up children, neighbours,
relations and incoming anchored references by the stored id the reference
resolved to, never by the caller's string. The `citation` blocks of
`get_section` and `get_section_context` name the stored id too.

### Fixed - the indexer and the link checker disagreed about anchors

Contributed by [@outoftheblue9](https://github.com/outoftheblue9) (#174).

`_split_explicit_id` lived in the link checker and was used nowhere else.
`parser/sections.py` had never heard of it, so the checker reported
`doc.md#custom-id` as a live target while `get_section` could not resolve it —
and the indexer slugified the braces INTO the id and left them verbatim in
`title`, producing `...-the-partial-file-is-removed-ex-cache42#2`. An anchor did not merely
go unhonoured; it corrupted both fields. The splitter now lives in the parser
and both halves import it, and the persisted `anchor` is the namespace
authority, with title-splitting kept as the legacy path so an index built before
this version keeps validating without a reindex. The ids those headings had
before stay resolvable as aliases.

### Unchanged

`INDEX_VERSION` stays at 3. The new fields are omit-when-empty and default on
read, so an existing index loads unchanged and simply has no anchors until its
next reindex — no forced reindex, per the 1.x contract. A document with no
explicit ids indexes to byte-identical ids, pinned by a regression test. A
document whose headings already carried a `{#...}` marker gets new primary ids
on its next reindex; the earlier ids stay as aliases.

### Added - every tool response says when the server is running superseded code

Contributed by [@outoftheblue9](https://github.com/outoftheblue9) (#175).

New response key `server_build_stale`, returned top-level on every tool response
when it applies, and in `_meta` where the caller's `meta_fields` keeps it.

An MCP stdio server cannot restart itself and cannot ask to be restarted: the
client owns the process lifecycle, the tool-list-changed notification re-fetches
the tool LIST rather than reloading Python, a server that exits is reported as a
failed connection and not respawned, and `os.execv` keeps the file descriptors
but not the completed `initialize` handshake. So the design is DETECT AND
DISCLOSE, never self-restart.

Two signals, both in `runtime_staleness`: the installed version against the
version this process loaded (`__version__` is resolved once and kept), and the
mtimes of `__init__.py` and `server.py` against the time the process started (the OS value on Windows and
Linux, otherwise the time the server module loaded), with two seconds of slack
because the Linux value can read up to a second early. The key is absent when
neither fires, so the response shape is unchanged for everyone unaffected.

- The default config strips `_meta`, so the top-level key is the one a default
  caller receives; the `_meta` copy is added only when `meta_fields` keeps it.
- The installed version is read through the same `importlib.metadata` lookup
  that resolves `__version__`, so a leftover `.dist-info` from an interrupted
  upgrade cannot make a fresh server report drift. Reading the directory beside
  the package could pick a different one than the lookup did, and then fire on
  every call until the process ended.
- The package DIRECTORY's mtime is deliberately not watched: Python writes
  `__pycache__/` there on first import after an install, so watching it would
  flag every freshly started server.
- A reinstall that hardlinks from a cache can leave a file's mtime older than
  the process, so the mtime signal can miss it; the version signal still
  catches a version change.
- **A VERSION MATCH IS NOT PROOF THE INSTALL TOOK.** A reinstall can fail to
  replace the console-script shim, which Windows locks while a process runs;
  `--version` then reports the new number while the shim starts the old entry
  point. That is not detected here. When an install appears to have had no
  effect, check the entry point, not the version.

Cached 5 s; `JDOCMUNCH_DISABLE_STALENESS_CHECK` set to any non-empty value
turns it off; the probe never raises, and logs a warning the first time it fails
in a process. Documented in `USER_GUIDE.md`.

## [1.146.0] - 2026-10-14 - posting rows on disk, a lighter Read hook, index-file by stored root

### Added - the Stage-A posting index is stored on disk instead of rebuilt in every process

Contributed by [@outoftheblue9](https://github.com/outoftheblue9) (#168).

`PostingIndex.build` re-read and re-tokenized every section body on the first
search of every process, then threw the result away at exit. The save that
produced the index had already done the same tokenization for
`compute_corpus_stats`, so the work was paid twice and kept neither time.

A new `<name>.postings.jsonl` sidecar keeps it. One row per section,
`[section_id, row_key, dl_title, dl_summary, dl_content, [term_ids]]`, and the
term strings once, in a vocabulary on the header line.

Measured with `benchmarks/posting_rows/measure.py` on this repository at
v1.145.3 (`git archive`, 14,588 sections), Windows, Python 3.12. Each time is
the median of 9 fresh processes, with 0 failed runs; the sizes are read once
after the full index. The full record, with each range, is
`benchmarks/posting_rows/results.json`.

    first search, sidecar present                     436 ms
    first search, JDOCMUNCH_POSTING_CACHE=0         2,218 ms
    incremental save, statistics from rows          4,414 ms
    incremental save, statistics from every body    4,344 ms
    sidecar / index file                   2.87 MB / 11.07 MB

The first search is where the change pays. The incremental figures are the
whole `index_local` call after a one-file edit; their ranges overlap, so this
corpus shows no measurable difference there.

⚠⚠ **The encoding is the design.** Section ids appear once each and term
strings once each. The same postings written with full section-id strings
measure 15.97 MB, 5.6x the sidecar. Rows, not postings, are stored because a
row can be checked and replaced one section at a time.

⚠⚠ **A stale posting sidecar returns wrong results silently, where
rebuilding every time was merely slow, so the file is given no authority of
its own.** Every row carries `sha256(title \0 summary \0 content_hash)` and
is used only when that key equals the key recomputed from the LIVE section.
One rule covers a torn write, an index updated by something that does not
maintain the sidecar, rows for deleted sections, and duplicate or
out-of-order rows: each costs a rebuild of exactly the sections that moved.

⚠ Two inputs a content key cannot see, both failed CLOSED. The tokenizer is
identified by a hash of `retrieval/tokenize.py`'s SOURCE, so a stop-word
tweak invalidates the file without anyone bumping a constant. And a row
whose body came back EMPTY while its `content_hash` says otherwise is never
persisted, since caching a body we could not read would freeze that section
behind a key that stays valid. A genuinely empty section hashes to
`sha256("")` and persists.

⚠ **An absent, corrupt or foreign sidecar degrades to a rebuild, never to
an error.** The file is decoded one line at a time and every field is
type-checked, so a byte that is not UTF-8 or a malformed row costs that row,
and a malformed header or vocabulary costs the file. Tests write each case
and run a search and an incremental save over a damaged file.

**The statistics stay exact on every save.** A full index derives `bm25_stats`
from the rows it builds. An incremental save reuses every row that still keys
to its section, reads and tokenizes only the sections that changed, and
derives the statistics from the result. With no usable sidecar it tokenizes
every section, as before. Every save that builds rows writes them, so a
missing sidecar is back after the next save. The stored block also records
which tokenizer counted it, in `bm25_stats.stats_tokenizer`.

⚠ `bm25.cap_df` is now the ONE producer of a capped `df` block, shared by
both paths, and its tie-break is the term rather than insertion order. Terms
arrive from a `set`, so the previous cap kept a different set of
equally-frequent terms at the boundary from run to run under
PYTHONHASHSEED, and in an order that followed the sections, so a full and an
incremental build of the same files could keep different terms. Counts were
never affected.

⚠ With rows on disk the statistics pass reads no kept bodies, so it no
longer fills the content sink the derived-sidecar rebuild in `index_local`
relies on (#142). That rebuild now reads each kept document itself, whole and
once, and slices its sections from it. Falling back to the index's
per-section loader would bring back the one-`open`-per-section cost #142
removed; `test_stats_pass_opens_each_kept_file_once` pins it.

**What changes for a caller.** One new index-owned file,
`<name>.postings.jsonl`, deleted with the index. `JDOCMUNCH_POSTING_CACHE=0`
turns the sidecar off. The stored `bm25_stats` block gains
`stats_tokenizer`. No tool, response key or `INDEX_VERSION` change.

`tests/test_posting_sidecar.py` (56).

### Changed - the Read interceptor no longer pays a whole CLI startup to say nothing

Contributed by [@outoftheblue9](https://github.com/outoftheblue9) (#171).

Claude Code fires `jdocmunch-mcp hook-pretooluse` as a fresh process on **every
`Read`**, and that process does very little: parse a JSON payload, test an
extension, stat a file, print at most one line. Everything else it cost was
startup: `verify_package_integrity()` (which calls
`importlib.metadata.packages_distributions()`, reading metadata for every
installed distribution, and caches nothing), the package `__init__`, and the
argparse tree.

`main()` now dispatches a bare `hook-pretooluse` before any of them.

Measured with `benchmarks/hook_path/measure.py`: 15 fresh processes per arm,
interleaved, 0 failed runs, Windows, Python 3.12, on this repository at v1.145.3
(14,588 sections). The record is `benchmarks/hook_path/results.json`, which
names the commit and the `src/` tree it timed and the baseline it timed against
(91e24a8, v1.145.5). The arm is named for each figure, and all are medians.
`python -m jdocmunch_mcp hook-pretooluse` against a real index, reading a real
indexed file: **987.7 ms** on the baseline (`hook_before`), **69.1 ms** with this
change (`hook_after`), on a floor of 38.7 ms for an interpreter that does
nothing (`interpreter`). One `verify_package_integrity()` call alone is 226.5 ms
(`integrity_check_after`). ⚠ The two hook runs do not print the same hint: the
baseline's hook knew nothing of the index and printed a shorter line (240 bytes
against 358), so the comparison is of the whole hook, not of one function.

⚠⚠ **The argparse tree was the SMALL half, and that inverts the premise this
started from.** On its own it would not have justified a second dispatch path.

⚠⚠ **`hook-posttooluse` deliberately does NOT get the fast path.** It fires on
Edit/Write rather than Read, it debounces, marks cross-process reindex state
and spawns a worker that then indexes a file, so the startup is a small part of
what it costs. And it is the hook that EXECUTES something: if exactly one hook
path keeps the supply-chain integrity check, it is the one that spawns a child
process.

⚠⚠ **The integrity check not running on the Read path is the one behavioural
difference, and it is deliberate.** Its only output is a stderr print, and
Claude Code sends stderr from a hook that exits 0 to the debug log -- "never the
transcript, and Claude never sees it". The check still runs on every other
subcommand, `hook-posttooluse` among them. ⚠ The guard is an EXACT one-argument
match, so `hook-pretooluse --help`, a typo'd extra argument and every other
subcommand still go through argparse unchanged.

⚠ **No logic is duplicated.** `_DOC_EXTENSIONS`, `_MIN_SIZE_BYTES`,
`_emit_additional_context` and `run_pretooluse` MOVED into a new
`cli/_hook_probe.py` whose
module-level imports are `json`, `os` and `sys`; `cli/hooks.py` imports them
back out, so `watch.py` and every existing test keep working against one
definition. Two copies of `run_pretooluse` would drift on what the hint says and
when, which is behaviour, not cosmetics. `pathlib`, `hashlib` and `subprocess`
now load inside the reindex functions that use them, and `pathlib` also left
`cli/main.py`'s module scope.

⚠ **`__version__` is now resolved on first access (PEP 562 module
`__getattr__`), not in the package body.** `cli/main.py`'s `_LazyVersionAction`
already claimed to protect "the lazy `importlib.metadata` lookup in the package
`__init__`" -- that laziness did not exist, so the Action was deferring an
f-string in front of an eager lookup every import paid.

`tests/test_pretooluse_fast_path.py` compares the fast path with a direct call
of `run_pretooluse` -- the function the argparse branch dispatches to, minus
argparse and the integrity check -- as real subprocesses: exit code, stdout
bytes, stderr bytes. It pins that the fast path is what actually ran, and that
`hook-posttooluse` still runs the integrity check.
`test_cli_output_encoding.py::test_main_calls_it_first` was rewritten from a
character-offset proxy to an AST walk: it asserted the reconfigure call sits in
the first 200 characters of the function body, which a comment explaining the
new branch broke while the branch itself called it on its first line.

### Changed - the console script and `python -m jdocmunch_mcp` no longer import the MCP SDK

Contributed by [@outoftheblue9](https://github.com/outoftheblue9) (#171).

`pyproject`'s `jdocmunch-mcp` entry point moved from `jdocmunch_mcp.server:main`
to `jdocmunch_mcp.cli.main:main`. The argparse tree now lives in a module whose
module-level imports are stdlib only, so `serve` is the one branch that reaches
`..server` and with it the SDK. In the same record, `import jdocmunch_mcp.server`
takes 686.7 ms on the baseline (`import_server_before`) and 691.9 ms on this
checkout (`import_server_after`) -- unchanged, because `serve` still pays for the
SDK -- while `import jdocmunch_mcp.cli.main` takes 9.2 ms on this checkout
(`import_cli_main_after`).

`src/jdocmunch_mcp/__main__.py` dispatches through `cli.main:main` too. It
imported `.server` before, so `python -m jdocmunch_mcp` -- the command the
watch login service runs -- loaded the SDK on exactly the path the console
script no longer did. `tests/test_main_module_entry.py` runs a real `-m`
subprocess and fails if an SDK module is imported.

⚠ `asyncio` is NOT at module scope: only `serve` and `watch` use it. ⚠
`--version` is a custom lazy `argparse.Action`: the built-in one interpolates
its string at `add_argument` time, which resolves `__version__` on every
invocation. It prints to stdout and exits 0, matching the built-in --
`parser.exit(message=...)` writes to STDERR and would have silently broken
anyone piping `jdocmunch-mcp --version`.

`from jdocmunch_mcp.server import main` keeps working, along with
`_force_utf8_stdio` and `_load_paths_from_arg`, per the 1.x contract.
`tests/test_cli_import_cost.py` ratchets the shape rather than the timing, so a
stray top-level import fails the suite.

### Fixed - the auto-reindex worker was spawned by a name the hook shell cannot resolve

Contributed by [@outoftheblue9](https://github.com/outoftheblue9) (#171).

`run_posttooluse` handed `subprocess.Popen` the bare string `jdocmunch-mcp`.
That is a PATH lookup, and the PATH a hook inherits is the one thing we already
knew does not work: `init._hook_invocation` resolves `shutil.which` to an
absolute path before writing the hook command into settings.json precisely
because Claude Code's hook shell carries neither `~/.local/bin` nor a user venv
nor a pipx shim (#39). The hook process therefore started fine and its child
did not, on exactly the installs that needed the absolute path -- and the
`except` swallowed it, so the only symptom was an index that quietly stopped
tracking edits. Reported and fixed first in jcodemunch-mcp; same shape here.

The spawn now goes through `_self_invocation()`: the absolute path this process
was launched with when its basename is our entry point, otherwise
`[sys.executable, "-m", "jdocmunch_mcp"]`, which needs no PATH lookup at all.
Real-subprocess tests run `python -m jdocmunch_mcp` and check that
`hook-reindex` is in its subcommand table and is dispatched.

A RELATIVE `sys.argv[0]` is never executed, and the `os.path.isabs` check that
enforces it is load-bearing rather than tidy: a relative path is re-resolved
against the hook's cwd, which is the checked-out and untrusted repository the
agent is editing, so a file named `jdocmunch-mcp` added by a hostile commit
would otherwise become the thing we run on every Edit. `os.path.exists` alone
is not a substitute -- a planted file exists.

The `except` stays non-fatal, because a background refresh is never worth
failing a hook for, but it now records an opt-in breadcrumb
(`JDOCMUNCH_HOOK_LOG`, the same switch jdoc#76's other breadcrumbs use), since a
permanently failing spawn was previously invisible. Default behaviour is
unchanged. Its clause is `(OSError, ValueError)`; `FileNotFoundError` is an
`OSError` subclass and stays covered, and `ValueError` is what `Popen` raises
for an unusable argv. The debounce stamp is deliberately not rolled back on a
failed spawn: a PATH failure is permanent, and the one transient case --
spawn refused under memory pressure -- is the condition jdoc#76's throttle
exists to avoid making worse.

`tests/test_hook_spawn_invocation.py` carries an AST ratchet over every call
that starts a process (`subprocess.Popen`/`run`/`call`/`check_call`/
`check_output` and `os.exec*`/`os.spawn*`) in `cli/hooks.py`: it fails if the
literal command name appears in the arguments in any shape -- a list literal, a
concatenation, an f-string, or a name bound to such a literal in the same
function -- and it is tested against each spelling and against the correct
`sys.executable -m` shape. A source guard pins the `isabs` check, and a test
pins that a failed spawn does not roll back the debounce stamp. No tool, schema
or INDEX_VERSION change; no CLI flag added or removed.

### Fixed - valid JSON that is not a valid payload crashed the hook handlers

Contributed by [@outoftheblue9](https://github.com/outoftheblue9) (#171).

The hint's delivery channel (JSON `hookSpecificOutput.additionalContext` on
stdout) is not part of this entry: it shipped in 1.140.0 as #129, credited
there. This entry is the crash alone.

`run_pretooluse`'s try/except covered only `json.load`, so five valid-JSON
shapes -- `tool_input` as a string, a top-level null/list/number, and
`file_path` as a number -- crashed with a traceback. A non-zero hook exit is a
non-blocking error whose FIRST LINE OF STDERR the transcript shows, so those
were putting "Traceback (most recent call last):" in front of users.

`run_posttooluse` read `data.get("tool_input", {}).get("file_path", "")` and
crashed on the same shapes, so guarding the reported handler alone would have
left its neighbour broken. Every `run_*` handler in `cli/hooks.py` and
`cli/_hook_probe.py` is now wrapped in `_guarded`, which swallows anything
unexpected, returns 0 and leaves the opt-in `JDOCMUNCH_HOOK_LOG` breadcrumb, so
a failure is observable rather than silent. The Read hook's breadcrumb tests the
environment switch with `os` alone and imports the writer only when logging is
on, so the leaf module's import set is unchanged.

`tests/test_hook_payload_shapes.py` does not name a handler. It enumerates every
`run_*` function in the hook modules, requires each to be guarded, cross-checks
them against the `hook-*` branches in `cli/main.py`, and runs each over every
shape both in process and through a real `python -m jdocmunch_mcp` subprocess,
so a handler added later is in scope the moment it exists.

### Added - the hint only fires when it would actually help

Contributed by [@outoftheblue9](https://github.com/outoftheblue9) (#171).

Steering a reader to `search_sections` for a file no index holds sends them
somewhere that cannot answer; steering them at a STALE index is worse, because
it answers with superseded content while the `Read` they were about to do would
have returned the right bytes. `_index_state` resolves a path to one of `fresh`,
`stale`, `unverified` or `unindexed` using only stdlib: it reads the tiny
`<name>.summary.json` sidecars for `source_root` (most specific root wins, since
indexes nest), then looks at the file's mirror copy.

⚠⚠ **Staleness is decided by CONTENT, with the mtime and the size only as cheap
pre-filters.** A source that is not newer than its mirror and has the mirror's
size is `fresh` without reading either: two stats, which is the common case. A
source that IS newer proves nothing on its own: indexing is keyed on a content
hash, and an incremental pass does not rewrite the mirror of a file whose hash
did not change, so a `touch`, a `git stash pop` or a revert to identical bytes
leaves the source permanently newer than a mirror that is still correct. And a
source of a different SIZE is compared whatever its mtime, because a changed
file can arrive with an older or preserved mtime (`cp -p`, `rsync -t`, a tar
extract). Only a source whose bytes differ from the mirror is `stale`. ⚠ The
bound that remains: an edit that keeps both the size and an older-or-equal mtime
is not seen. With a 273,907-byte file touched forward so the content comparison
runs, the whole hook takes 68.1 ms (`hook_after_touched`) against 69.1 ms for the
same file untouched (`hook_after`), in the harness described above.

⚠ **Some formats are mirrored as PREPROCESSED text**, not verbatim: `.mdx`,
`.ipynb`, `.html`/`.htm`, `.xml`/`.svg`/`.xhtml`, `.tscn`/`.tres`, `.jsonc` and
`.json` are converted before storage, so a byte comparison would call every
newer one stale. For those the gate never claims staleness: a newer source is
`unverified`, and `unverified` says nothing. The verbatim set is tied to
`preprocess_content` by a test, and the comparison replays the two ways a
verbatim mirror still differs (a leading BOM is dropped, and invalid UTF-8
becomes U+FFFD). A sidecar whose JSON is not an object is skipped instead of
aborting the scan for every healthy index.

`fresh` steers. `stale` reports the staleness and steers NOWHERE, naming real
remedies: the `jdocmunch-mcp index-file <path>` CLI subcommand, the
`index_local` tool, and the `watch` daemon. (There is no `index_file` MCP tool,
and a test now checks every tool a hint names against the server's tool list.)
`unverified` and `unindexed` say nothing. ⚠ The hook deliberately does NOT
reindex: `incremental_save` runs `compute_corpus_stats` over the whole corpus
with a content loader regardless of how small the edited file was, and `Read` is
a far hotter trigger than `Edit` -- the same unbounded fan-out that jdoc#76
records as having "took down a 16 GB machine". It also could not help the read
that triggered it.

⚠⚠ **Where `DOC_INDEX_PATH` must be set.** The gate finds the store from the
hook process's own environment: `DOC_INDEX_PATH` if it is set there, else
`~/.doc-index`. Hooks run in the environment Claude Code runs in, not in the MCP
server's. A user who sets `DOC_INDEX_PATH` only in the `env` of the MCP client's
server entry, which reaches `serve` and nothing else, will find the hint gone
silent where it used to fire on every large doc file, because the hook looks in
the default store, finds no index and reads the file as `unindexed`. Set it in
the environment Claude Code is launched from (a shell profile, for example) and
the hooks see the same store as the server. This is disclosed rather than
changed: the hook reading its own environment is what keeps it free of the
server's configuration.

### Fixed - `index-file` finds a file's index by its stored root, not by folder name (#172)

`index-file` decided which index owned a file by comparing the names of the
file's ancestor folders with index names. It never read the `source_root`
each index stores. Two things followed.

- **An index named something other than its folder was never found.** Built
  with `index-local --path docs --name handbook`, every `index-file` call
  returned "File not in any index". The PostToolUse edit hook runs
  `index_file` and ignores a failure, so an agent's edits never reached that
  index and nothing said so. The same held for a folder whose name has a
  space, which is why `--name` existed on `index-file` (#38).
- **An ancestor folder that shared an index's name took the file over.** With
  `.../eq/corpus` indexed as `eq`, editing `corpus/GUIDE.md` re-rooted the
  file at `.../eq`, reported success, and added its sections a second time as
  `corpus/GUIDE.md`. The real document's sections stayed stale.

The owner is now the local index whose stored root contains the file, and
the longest root wins, so a nested index beats the one above it. The Read
hint from the entry above uses the same rule, so the refresh it suggests
updates the index it named. The folder-name match remains for an index saved
before roots were stored, and it now skips an index whose stored root is a
different directory.

**What changes for a caller.** `index-file <path>` works without `--name` for
a custom-named or spaced-folder index, where it used to fail. `--name` still
picks an index explicitly. A file under no index's root is still refused.

`tests/test_jdoc_172_index_file_owner.py` (7). With the fix reverted, 5 fail.
`test_v1_73_0.py` had pinned the old failure and now pins the success.

## [1.145.5] - 2026-10-14 - a cold search checks each document's path once

### Changed - a cold search checks each document's path once, not once per section (#169)

Contributed by [@outoftheblue9](https://github.com/outoftheblue9).
The first `search_sections` in a process builds the posting index by reading
every section body back from the content mirror. Each read went through
`_safe_content_path`, which resolves the path to make sure it stays inside the
mirror, so a document with 50 sections was resolved 50 times.

Measured with `benchmarks/content_paths/measure.py` on this repository at
v1.145.3 (`git archive`, 14,588 sections), Windows, Python 3.12. Each figure
is the median of 5 fresh processes, both sides searching the same index, with
0 failed runs; the record is `benchmarks/content_paths/results.json`.

    first search, before             4,006 ms   14,465 path checks   2,624 ms in them
    first search, after              1,440 ms      529 path checks     103 ms in them

The harness wraps the check with a counter, which adds the same small cost to
every call on both sides.

⚠⚠ **The reuse lasts for one posting-index build and not one call longer.**
The loader belongs to an index that stays in the process-wide index cache and
is handed to every later tool call. If it kept its answers, a check made
before a symlink appeared in the content mirror would approve a read after
it did. So `PostingIndex.build` opens a scope on the loader, each document is
checked once inside it, and the answers are dropped when the build ends,
including when it raises. Every other read resolves afresh, as before. The
build is synchronous, which is what keeps one tool call's answers from
another's reads; the answers are also per thread, so `index_local` on its
worker thread never shares them.

⚠ Inside a build the window is wider than before: one answer covers every
later read of that document in the same build, not one open. A file swapped
for a symlink mid-build can add its target's terms to the posting index until
the build ends; it cannot put text in a response. Refusals are kept the same
way, so a document that already escapes is refused for all its sections.

Two tests use real symlinks. One swaps a mirrored file after a cold search
and reads it through the cached index: refused. The other builds over a
mirror that already holds an escaping document: none of its target's terms
are indexed.

No tool, key or behaviour change for a caller. `tests/test_content_sweep_scope.py` (9).

## [1.145.4] - 2026-10-14 - two refresh paths re-admitted files the corpus rules exclude

### Fixed - two refresh paths re-admitted files the corpus rules exclude (#165, #166)

Reported by [@randyhbh](https://github.com/randyhbh), with a repro for each
path. An index built with `--extra-ignore-pattern` stores the patterns
(`corpus_shape_patterns`, #116), and #115 says a refresh must not reinstate a
file the corpus excludes. Two refreshes did.

- **The watcher (#165).** Discovery names a repo `local/<name>`, and the
  watcher passed that handle straight to the index lookup, which then
  searched for `local/local/<name>` and found nothing. The `.gitignore` still
  applied; the stored patterns never did. The #115 tests had passed the bare
  name, so none of them fed the watcher the name discovery produces. The new
  tests build it from discovery.
- **The PostToolUse edit hook (#166).** It checked only the file extension,
  so an agent's edit of an excluded file added it. The hook now skips a file
  the owning index's `.gitignore` or stored patterns exclude, and
  `index_file` reports that as `skipped: true` with
  `reason: "excluded_by_corpus_rules"`, not as an error.

`jdocmunch-mcp index-file <path>` is unchanged: a person naming a file still
gets it indexed, the same explicit-path bypass `index_local(paths=...)`
documents. A file one of these paths already admitted stays until the next
full `index-local`, which drops it.

## [1.145.3] - 2026-10-12 - `**/` in `path_glob` required at least one directory

### Fixed - `**/` in `path_glob` required at least one directory (#163)

Reported and fixed by [@vishalhabib99](https://github.com/vishalhabib99).
`path_glob` went through plain `fnmatch`, which reads `**` as `*`, so the `/`
after it still had to be there. The tool schemas' own example, `api/**/*.md`,
missed `api/auth.md`, and `**/*.md` missed every document at the root. From
`search_sections` the empty answer also carried `absence_evidence`, so it
read as "nothing here" when the filter was mis-scoped.

A `**/` that is a whole path segment now also matches zero directories, in
`get_toc`, `get_toc_tree`, `count_sections`, and the shared pre-filter behind
`search_sections` and `find_code_examples`.

**What changes for a caller.** A glob containing `**/` can return documents it
used to skip: the direct children, and root files for a leading `**/`. No glob
returns fewer. The plain `fnmatch` result is tried first and decides alone
when it matches, and a test checks that over 8,000 generated cases. A glob
with no `**/` behaves exactly as before, `*` still crosses `/`, and no key,
field or tool changed.

Their first form tried every combination of kept and dropped `**/`. Review
replaced the inside of the helper before release, for three reasons:

- That is 2^n `fnmatch` calls per section. 16 globstars measured 173 ms for a
  single path that didn't match. It now walks segment boundaries, bounded by
  pieces x boundaries squared; the same input takes under 1 ms.
- Any `**/` could be dropped, so `api**/*.md` began to match `apix.md`. Only
  a `**/` that is a whole segment counts now.
- A glob with no `**/` that didn't match paid for a second, identical
  `fnmatch`. It's one match again.

`tests/test_path_glob_globstar.py` (15, theirs) and
`tests/test_path_glob_bounds.py` (10). Ours counts regex calls against the
bound, with no timing in it, and checks the walk against their combination
form as the oracle.

## [1.145.2] - 2026-10-06 - the watcher walked through directory symlinks out of an indexed root

### Fixed - the watcher walked through directory symlinks out of an indexed root (#154)

Reported by [@Indie-Siggi](https://github.com/Indie-Siggi), who also traced
the cause and pointed at jcodemunch's fix for the same thing.

`watch` handed every root to one recursive `awatch`. On Linux inotify and
under polling, watchfiles walks the tree to register it and follows directory
links while it does, before any filter runs. Indexing never follows them
(`followlinks=False`). So a symlink inside a root made the watcher register a
tree that indexing never reads: their root with one symlink to `/usr/share` held
4,393 inotify watches, and one to `/` (a Wine prefix's `dosdevices/z:`)
walked the readable filesystem. Reproduced here on inotify with watchfiles
1.3.0: a root of 2 directories with a symlink to `/usr/share` held 2,476
watches.

No file outside a root was ever indexed this way. An event's path is resolved
before it is matched to a root, and a path that resolves outside every root
is dropped. The cost was watches, the walk, and the errors from #155.

On Linux and under polling the watcher now enumerates the real directories
under each root with `os.walk(followlinks=False)` and watches that set
non-recursively. watchfiles doesn't expose notify's `follow_symlinks`, which
is why the set is enumerated. macOS and Windows native watching take one
recursive watch per root, do no such walk, and are unchanged.

The set is pruned by one rule, "not a directory symlink". Discovery also skips
dot-directories and ignored paths, and the watcher deliberately doesn't: a
directory that discovery reads and the watcher skips is a directory whose
edits are never seen.

A non-recursive watch has to be told about a new directory, so three things
came with it:

- A directory added or removed under a watched one re-enumerates and re-arms.
- A file written into a new directory before that directory has a watch
  raises no event. Each directory that is new since the last armed set is
  read once, after the new watches exist.
- The rediscovery pass (30 s by default) also compares the directory set, in
  case a directory event never arrived.

Not changed: a directory renamed out of a root still leaves its documents in
the index until the next full index, as it did under the recursive watch.

`tests/test_jdoc_154_watch_no_link_descent.py` (16). One counts the inotify
watches of the real `watch` process, Linux only: 28 before the change, 2
after. One runs the real process under polling on every platform. Run on
Linux here under WSL as well as on Windows.

## [1.145.1] - 2026-10-06 - one root the watcher could not set up stopped the watch of every root

Four fixes to `watch`, all on one mechanism: every locally-indexed root goes
into a single `awatch` call, so a failure on one root is a failure on all of
them. [@Indie-Siggi](https://github.com/Indie-Siggi) reported #155 and #156
and fixed both. #159 and #160 were found reviewing the second fix. #154, from
the same report, is still open: the watcher follows links out of an indexed
root, and nothing here changes that.

### Fixed - a directory the watcher can't read under one root stopped the watch of every root (#155)

Reported and fixed by [@Indie-Siggi](https://github.com/Indie-Siggi) (#157).
Every locally-indexed root goes into one `awatch` call. A directory the user
can't read under any of them made watchfiles raise `PermissionError` during
setup, and then no root was watched: an edit in a readable repo was never
re-indexed. `awatch` now gets `ignore_permission_denied=True`, so the
unreadable directory is skipped and the rest is watched. The argument needs
watchfiles 0.20.0; the floor here is 0.21.0.

`tests/test_watch_permission_denied.py` runs the real `watch` in a subprocess
with a mode-000 directory under one root. It's skipped on Windows and as root,
where mode 000 doesn't bind.

### Fixed - a recurring `awatch` error restarted the watch loop at once and used a full core (#156)

Reported and fixed by [@Indie-Siggi](https://github.com/Indie-Siggi) (#158).
After an error the loop logged a WARNING and began the next cycle immediately.
Their measurement on the #155 reproduction: 116% of a core and about 50,000
log lines in 14 s, against 0% and 4 lines with the fix.

The next attempt now waits 1 s, doubling per consecutive error up to the
rediscovery interval (30 s by default). A cycle that ends without an error
resets it, and a stop request still ends the watcher at once. The first error
of a streak is printed, so `watch` without `--quiet` and the log file show it.
The WARNING text changed: it carries the streak count and the delay.

Two defects in that retry path were found in review and fixed before release:

- **#159.** The delay was computed as `1.0 * 2 ** (n - 1)` and capped
  afterwards. At n = 1025 the int can't convert to float, and the
  `OverflowError` came from inside the `except` handler, so the watcher
  exited. At the default ceiling that's about 8.5 hours of one recurring
  error, computed from the constants. The exponent is now capped first.
- **#160.** Rediscovery ran only in a monitor task whose first pass came one
  interval after the cycle began, and a cycle that failed at once cancelled it
  before that. So while `awatch` kept failing, a root that had vanished stayed
  in the set and was retried forever. This predates #158: on earlier versions
  the same state was the tight loop. One discovery pass now follows each retry
  wait.

`tests/test_watch_error_backoff.py` (1, theirs) and
`tests/test_watch_error_streak.py` (2). Both of ours fail with their fix
removed.

## [1.145.0] - 2026-09-24 - an incremental index spent its time on files that had not changed

Most of this release comes from one report. [@LuigiNicaPRO](https://github.com/LuigiNicaPRO)
profiled an incremental `index_local` on a 3,771-file corpus (#140) that
took about 28 s whether 1 file changed or 50. It was split into #140, #141,
#142 and #143, and a fifth issue, #146, turned up while they benchmarked one of
the fixes. #151 was found while profiling #142. #138 (@sdjrdriver) is
separate: a savings figure stuck at zero.

### Fixed - `related.json` was written pretty-printed (#151)

Found while profiling #142. `related_persist.write` used `json.dumps(indent=2)`
for a file that every reader parses with `json.loads`. The related-sections
file is rewritten on every index, full and incremental (#117). It's now
written with compact separators. On a synthetic 36,000-section graph: 2.37 s
→ 0.33 s to write, 76.9 MB → 41.8 MB on disk, and the same 0.42 s to parse.
The content and schema are unchanged, and a file written by an earlier
version still loads.

The boilerplate, duplicates and terms sidecars are also indented and were
left alone: they're small, and there was no measured cost to claim.
`tuning.jsonc` and `_groups.jsonc` stay indented because people edit them.

`tests/test_jdoc_151_compact_related_json.py` (3). The format test fails on
the old code. The round-trip and old-file tests pin behaviour that must hold
either way.

### Fixed - an incremental index read every section body twice (#142, part 1)

Reported by [@LuigiNicaPRO](https://github.com/LuigiNicaPRO) as part of #140:
73,814 `_loader` calls for 36,925 sections on one incremental run.

The two passes were the BM25 stats recompute inside `incremental_save`, and
the rebuild of the four derived sidecars in `index_local` (#117). The profile
couldn't show the second, because both go through the same loader.
`incremental_save` takes a new optional `content_sink` dict, and the stats
pass records each kept body it reads there. The sidecar rebuild checks it
after the in-memory text of this run's changed files and before reading from
disk. Only KEPT documents' reads are recorded, because those are the only
old reads still valid after the save. `index_file` and `index_repo` pass
nothing and behave as before.

Measured on a synthetic corpus (3,000 files, 35,991 sections, one changed
file, Windows, median of 3): 44.03 s before, 37.67 s after. Peak traced
memory was 572 MB before and 575 MB after. The rebuild already held every
body in memory, so recording them earlier doesn't add a second copy.

### Fixed - the BM25 stats pass opened a file once per section (#142, part 2)

A profile of that 36k-section incremental run put 25.6 s of 48.5 s in the
stats pass's reads: 35,989 `open`s, one per section. Tokenizing, the actual
BM25 work, was 5.3 s. The stats pass now reads each kept file whole, once, and
slices its sections from it. Only one file is held at a time, because a
document's sections are contiguous. The slice is taken on BYTES, as the
per-section loader does. A character slice would drift after the first
multibyte character and still produce plausible tokens, so a test compares
the stats against the per-section loader on accented and CJK text. The cache
exists only for this pass: kept files can't change until the save's writes,
whereas a cache on the index's long-lived loader could serve old bytes after
a save.

Same corpus: 37.46 s → 30.45 s, and peak memory unchanged at 575 MB. With
part 1, this incremental run went from 44.03 s to 30.45 s. Two mutations
were caught: a character slice fails the multibyte test, and the
per-section loader fails the one-open-per-file test.

⚠ **The BM25 delta #142 proposed was measured and NOT built.** Recomputing
costs 5.3 s of tokenizing on this corpus, and an exact delta isn't possible
from the stored stats. `df` is capped at the top 5,000 terms, and on this
repository the cut falls inside a 1,848-term tie at count 1, where section
order picks the survivors. An exact delta would need the uncapped counts
stored and a total tie-break, which moves ranking at the margin. That trade
isn't worth 5.3 s.

⚠ Found along the way and NOT changed here: section order breaks that tie,
so a full build and an incremental build of the same files can already keep
different rare terms in `df`.

`tests/test_jdoc_142_shared_content_read.py` (3). Without the reuse, the
read-count test sees 354 reads where the limit is 177. The equivalence test
compares all four sidecars against a fresh full build, and turns red when
the sink returns empty bodies.

### Fixed - with `DOC_INDEX_PATH` set, the CLI wrote sidecars under `~/.doc-index` (#146)

Reported by [@LuigiNicaPRO](https://github.com/LuigiNicaPRO), who found it
while benchmarking #144 and traced it to the exact call.

The CLI's `index-local` calls `index_local` without `storage_path`. `DocStore`
has honoured `DOC_INDEX_PATH` on its own since #37, so the index went where
the variable pointed. The sidecar writers fell back to `~/.doc-index` on
`base_path=None`. So with the variable set, the index went to one root and
its embeddings, related-sections, terms and boilerplate files went to the
home root. There they overwrote the live files of any index with the same
name. The MCP server passes the variable explicitly, which is why it never
showed there.

⚠ **It was eleven fallbacks in ten modules, not four.** The saved weights, replay log, repo
groups, savings counter, telemetry database, drift record and duplicates
sidecar had the same fallback. Every root now resolves through
`storage/paths.py`, which reads the variable at call time. A ratchet test
fails if any other module builds its own `".doc-index"` path. It was checked
against that exact shape, and a docstring mentioning the path doesn't trip it.

⚠⚠ **The embeddings sidecar needed a migration, not just a path fix.**
Anyone who ran the CLI this way before has their vectors under the home root.
Once the path is correct, the first pass would find nothing at the new root
and re-embed the whole corpus. So `cache.load` falls back to the home copy
for reading, only when `base_path` is `None` and the variable is set. The
pass gets its cache hits and writes every vector next to the index in one
rewrite. The home copy is never modified, because it may belong to a separate
home-root index with the same name. `cache.identity` deliberately does NOT
fall back: if it did, #141's append path would match the home header and
append rows to a new file with no header. A test covers that. `DocStore`'s
existing read fallback now names the home root explicitly, so semantic search
keeps finding those vectors until the next CLI pass moves them.

For the other files there is nothing to migrate. The server already read
them from `DOC_INDEX_PATH`, so a CLI run now writes where the server reads.
One visible effect: for a CLI user with the variable set, the savings counter
now accumulates in the same file the server uses, instead of a separate file
under the home root.

`tests/test_jdoc_146_doc_index_path_everywhere.py` (8). Real-home access is
redirected into `tmp_path`. Proven by mutation: master's code fails 5; removing
the read fallback fails the no-re-embed test; giving `identity` the fallback
fails 2; pointing `DocStore` back at `_cache_path(None)` fails the server test.

### Fixed - an incremental index parsed the embeddings sidecar three times (#140)

Reported by [@LuigiNicaPRO](https://github.com/LuigiNicaPRO), with a profile
of a 3,771-file corpus and a 279 MB sidecar. #141 and #143 were split out of
the same report.

Three full reads of the same file happened per incremental run: `load` in the
embed pass, the rescan in `append_entries` (reached through
`_ensure_sidecar_from_sections` after the save), and `stored_hashes` for the
#107 coverage report. The keys on disk are now remembered per sidecar, and the
later two reuse them. After #141 the embed pass appends, and the memo follows
our own writes, so an incremental run now parses the file once.

⚠⚠ **The memo is trusted only while the file's size AND `mtime_ns` still
match what was recorded.** The reporter's own suggestion was to pass the
parsed view along, which would have made the coverage report describe the
file as it was at the start of the run. #107 exists because a total vector
loss once exited 0 unnoticed, so that report must describe the disk. With the
stat check, anything else that appends, rewrites or deletes the file forces a
real read. Size alone isn't enough: a same-size rewrite is caught only by the
mtime, and a test covers that case.

Measured on a 289 MB sidecar (36,925 rows of 384 dimensions, Windows, median
of 3): `append_entries` 3.52 s → 0.00 s, `stored_hashes` 3.61 s → 0.01 s,
identical keys. The memo adds 3.9 ms to `load`. `load` itself stays, and it is
now the one full parse.

`tests/test_jdoc_140_sidecar_parsed_once.py` (8), including an end-to-end
incremental `index_local` that asserts `load` is the only full read. Proven by
mutation: a memo that is never used turns 4 tests red, a memo trusted without
the stat check turns 2 red, and a size-only check turns the same-size rewrite
test red.

### Fixed - an incremental embed pass rewrote the whole embeddings sidecar to add a few rows (#141)

Reported by [@LuigiNicaPRO](https://github.com/LuigiNicaPRO) as part of #140:
5.6 s per incremental run to rewrite a 279 MB sidecar.

Without `prune`, `embed_sections` started from every cached row, added this
pass's vectors, and rewrote the file atomically. With a matching identity
that is the same set of keys an append produces. It now appends through a new
`cache.append_rows`, which takes the keys the pass already loaded instead of
rescanning the file.

⚠⚠ **The full rewrite still runs wherever it does real work.** An identity
rotation (#109) uses it to retract old-width vectors. `prune=True` (#107)
uses it to drop rows. A missing sidecar, or one with a matching header but no
readable rows, gets its header written and is repaired. All the existing
#107/#109 tests pass unmodified.

⚠ **The file's size is unchanged by this.** The rewrite already kept the
rows of superseded hashes, since only `prune` drops anything. #141's own text
said an append would start accumulating them; that was wrong, and no
compaction is added.

Two cases needed care. A key can be present and still miss, because an empty
stored vector is falsy. So a row is appended whenever the stored vector
differs, and `load` keeps the last row for a key. A torn trailing line from
a crash mid-append is terminated first, so the next row isn't glued onto the
fragment and dropped.

Measured with a 289 MB sidecar (36,925 rows of 384 dimensions, a
fake provider, Windows, median of 3): a 3-section pass took 12.99 s before
and 5.00 s after, with 36,927 rows either way. Most of what remains is parsing
the sidecar, which is #140.

**Independently verified by the reporter** on the real corpus (279 MB
sidecar, 36,925 sections, fastembed, macOS arm64, two fresh-copy trials per
side): `embed_sections` 10.3 s → 4.6 s and the whole run 44.7 s → 38.0 s,
with the slowest run on the fix still 3.1 s faster than the fastest on
master. The resulting sidecars were byte-identical on both sides.

`tests/test_jdoc_141_sidecar_append.py` (7). Each guard was proven by removing
it: the append path, the `prune` exclusion, the newline guard, and the
changed-vector comparison each turn one test red. The identity check is not
proven, and can't be today: `load` already returns nothing on a mismatch, so
the check never decides anything. It is kept as a backstop and the code says
so.

### Fixed - the section loader resolved the content root once per section (#143)

Reported by [@LuigiNicaPRO](https://github.com/LuigiNicaPRO) as part of #140,
with a profile: 179,486 `realpath` calls and 4.8 s on one incremental run over
36,925 sections.

`DocStore._safe_content_path` called `content_dir.resolve()` on every call, and
the loader an index uses to read section bodies called it once per section with
the same directory. The loader now resolves the root once, when the index is
loaded, and passes it in through a new optional `resolved_root` argument.
`raw_doc_bytes` does the same. The loader's `exists()` probe is gone too:
`open()` already raises for a missing file, and the handler returns `""`.

⚠ **Only the ROOT's resolve moved.** Each candidate path is still resolved on
every call, because that is the escape guard. A symlink inside the content
directory can point outside it, and only resolving the candidate catches that.
If a root moves after the index loads, reads refuse. They can't escape.

Measured on this repository's own index (14,225 section loads, Windows,
median of 5): 4.32 s before, 2.46 to 2.63 s after, and `realpath` calls per
pass halved from 28,450 to 14,225. The reporter's macOS profile showed about
2.5 `realpath` calls per load against 2 here, so their saving may differ.

`tests/test_jdoc_143_resolve_root_once.py` (6). The resolve-count test fails
without the fix. The escaping-symlink test was proven by replacing the
candidate's `resolve()` with `abspath`, and it fails.

### Fixed - four tools reported zero tokens saved on any index read back from disk (#138)

Reported by [@sdjrdriver](https://github.com/sdjrdriver), who named all four
sites and the cause correctly.

`search_sections`, `get_toc`, `get_toc_tree` and `get_document_outline`
computed the bytes a caller would otherwise have read by summing each section's
`content`. `Section.to_dict` does not persist `content` for a section that has
byte offsets, which is nearly all of them, so once an index was loaded from disk
the sum was 0. `estimate_savings` floors at 0, so `tokens_saved` was 0 on every
call. Only structured OpenAPI sections (`byte_end == 0`) keep their content, so
an OpenAPI index had a partial baseline. That number was wrong and nothing
showed it. `get_section`, `get_sections` and `get_section_context` were already
correct because they read the cached file size.

The four tools now use the same source, through a new
`DocStore.raw_doc_bytes`: the summed sizes of the distinct cached files the
response covers. This reconstructs the quantity the old code meant to compute
because sections partition a document rather than nesting. The README measured
15,967 bytes on disk, and its 19 section bodies also sum to 15,967. A glob on
`get_toc` or `get_toc_tree` now narrows the baseline to the matched files.
Before, it counted the whole index.

Measured on this repository (315 documents, 14,563 sections, 33 of them carrying
content after reload). Every call was 0 before the fix:

| call | `tokens_saved` after |
|---|---:|
| `search_sections`, three queries | 21,203 / 69,351 / 130,341 |
| `get_toc(path_glob="docs/*")` | 35,587 |
| `get_document_outline`, README.md / CHANGELOG.md | 3,262 / 31,006 |
| `get_toc`, `get_toc_tree`, no glob | 0 |

⚠ **The last row is correct and stays 0.** A TOC of 14,563 sections is larger
than the 1.44 MB of documents it describes, so it saves nothing, and the floor
reports that.

⚠⚠ **This raises the savings this package reports about itself.** The
anonymous counter is on unless `JDOCMUNCH_SHARE_SAVINGS=0`, and these are four
of the most-called tools. So any total that spans this release mixes two bases,
and the step at the upgrade is the corrected measurement starting, not growth.
Earlier totals are not recomputed: the calls were never recorded with a
baseline, and a rebuilt history would be a guess. `TOKEN_SAVINGS.md` says so
beside the counter it describes.

`tests/test_jdoc_138_raw_bytes_baseline.py` (8) reloads the index from disk and
asserts no section carries content before any tool is called. Without that
check, a future change that round-trips content would make the old code pass
too. With the four tool edits reverted, 6 of 8 fail. The other two test the
helper itself.

## [1.144.0] - 2026-09-21 - a repository's documents had no time, and the commit date was already in hand

### Added - document recency: `index_repo` change set, and `mtime` on `list_docs`

Closes #135 and #136, both designed by
[@whakomatic](https://github.com/whakomatic) on #134, follow-ups to #132.

`index_repo` now returns `changes`, `changes_total` and `changes_truncated` on
every success path, built by the same helpers `index_local` uses — moved to
`tools/_changes.py` so the ordering, the 50-entry cap and the truncation
disclosure are one implementation rather than two that drift.

A repository has no per-file modification time. Git stores none in a tree
object, and a checkout stamps every file with the moment it was fetched, which
says nothing about when anything was edited. The commit is a repository's only
edit event, and the date was already being fetched and thrown away:
`fetch_head_commit_sha` read `sha` from `GET /repos/{owner}/{repo}/commits/{ref}`
and discarded `commit.committer.date` sitting beside it. So the date costs no
extra request and no rate-limit budget.

Each document's time is now stored in the index, by all three indexing tools,
and `list_docs` returns it as `mtime` per document — omitted, never null, when
none is known. `_meta.docs_with_mtime` says how many carry one, so a partially
filled index, an index written before this change, and a complete one are
distinguishable rather than looking identical.

⚠⚠ **The two producers render time differently and a caller must read the
offset.** `index_local` emits naive local time (`2026-09-18T14:18:02`), matching
`indexed_at`; that shipped in 1.142.0 and cannot change on 1.x. `index_repo`
emits an offset-aware string (`2026-09-20T13:15:39+00:00`). Comparing the two
without reading the offset is wrong by the local UTC offset. Both tool
descriptions say so.

⚠⚠ **Never a bare `Z`.** `datetime.fromisoformat` gained `Z` support in 3.11 and
this package supports 3.10, which is in the CI matrix. Measured on 3.10.11,
`'2026-09-20T13:15:39Z'` raises `ValueError: Invalid isoformat string` while
`+00:00` parses. **No developer box newer than 3.10 can see that failure**, so
`normalize_commit_date` converts GitHub's `Z` rather than passing it through.

⚠ `list_docs` reads the **stored** time, not a `stat()`. It already stats every
document for `byte_size`, so a live time would be free and fresher — and it
would make `mtime` mean filesystem-time on a local index and commit-time on a
repository one. One index, one meaning.

⚠ `index_file` is unchanged as an interface and stores its one file's time, so
the PostToolUse edit hook keeps the most recently edited document current. It
gains no `changes` list: that would be one entry whose path the caller supplied
and whose status is already in `is_new`.

Measured cost of the new key, since an unbounded list on 1.x cannot be bounded
later: **+30 bytes per document**, +29.6% on a 125-document index and +8,130 B
on a 271-document one. `list_docs` is uncapped and jdoc has no response ceiling,
so nothing refuses.

⚠ `DocIndex.file_mtimes` had to be named in `_index_to_dict`, which is an
explicit allow-list and not `asdict()`: a field added to the dataclass and to
every save/load signature still round-trips as empty until it appears there.
Additive: no key renamed or removed, no parameter added, `INDEX_VERSION`
unchanged, and an index written before this reads back as `{}`.

`tests/test_jdoc_135_136_document_recency.py` (14). Proven non-vacuous — with
the serializer line removed, 5 of them fail.

## [1.143.0] - 2026-09-19 - init asks once about semantic search

### Added - `init` asks once whether to turn semantic search on

A default install has no embedding provider, `init` never mentioned one, and
`use_embeddings="auto"` then resolves to word matching. A user could run
jdocmunch for months without learning that the better retrieval mode existed.
On a public benchmark of 492 real user questions over 6 documentation sets
([jdoc-rerank-bench](https://github.com/jgravelle/jdoc-rerank-bench)), semantic
retrieval put a direct answer in the top 5 results for 47% of questions, against
34% for word matching. That gap was the largest effect the study measured,
larger than the reranker the study was built to evaluate, which did not ship.

`jdocmunch-mcp init` now checks for a provider before it indexes. If one
resolves, it says which and indexes with embeddings. If none does, it asks once.
**The default answer is no.** On a yes it prints and then runs
`python -m pip install "fastembed>=0.8.0"` in its own interpreter (about 160 MB,
onnxruntime and not torch), downloads one model file from huggingface.co
(87 MB), and indexes with embeddings. Nothing from the indexed documents leaves
the machine.

- **`--yes` does not answer this question.** It accepts config edits. A scripted
  install opts in with the new `--with-embeddings`.
- `--dry-run` prints the command and both sizes and touches nothing.
- No usable pip (a `uv tool` or `pipx` install has none), a failed install, or a
  failed download: `init` prints the manual command for each install style and
  indexes with word matching. It never raises. After a failed download the index
  step is told `use_embeddings=False` explicitly, because `fastembed` is
  installed by then and `"auto"` would retry the download silently.
- The MCP server still never installs or downloads anything unasked. README,
  "Background behavior, fully disclosed", carries the disclosure, and a test
  binds the README text to the numbers the prompt quotes.

`fastembed` stays an optional extra. A word-matching install does not acquire a
native runtime it never calls.

### Added - `doc_list_repos` says which indexes are words-only

Each row carries `has_embeddings`, read from the presence of the embeddings
sidecar without opening the index. When any index lacks embeddings,
`_meta.embeddings_tip` says how many and gives the one command that fixes it.
Measured on a store of 8 indexes: 4,120 to 4,505 response bytes. One boolean per
row, so it grows with the row count and nothing else.

### Changed - the word-matching search tip names the missing piece

`search_sections` on an index without embeddings used to say "Re-index with
use_embeddings=True". On a default install that does nothing, because there is no
provider to embed with. The tip now gives the install command first and the
re-index second. Same `_meta.tip` key.

### Docs - ROADMAP records the rerank stage and Jev as gated, not shipping

The study behind the figures above tested a local cross-encoder that re-orders
the top results. It gained +0.097 and +0.058 nDCG@5 and made 14.9% and 13.7% of
queries worse against a limit of 12% set before any score, so it does not ship.
Jev, the hosted provider planned as the second arm, was never run: the criteria
compare it against a local reranker that has passed, and none has. This package
contains no Jev code and makes no call to it. `ROADMAP.md` carries the bar both
would have to clear.

## [1.142.0] - 2026-09-19 - the change set index_local already had

### Added - #132: `index_local` returns the change set it already computed (whakomatic)

Contributed by **whakomatic**, who wrote the feature, the tests and the cap.

Change detection produces the new, changed and deleted file lists on every
`index_local` call, and the discovery walk reads each file's modification
time. The response reduced both to three counts, so a caller wanting a
"recently edited" view at session start had to walk the tree again. The
response now carries what was already in hand:

- `changes`: one `{doc_path, status, mtime}` entry per affected file. `status`
  uses the same `new` / `changed` / `deleted` words as the count fields.
  `mtime` is ISO 8601 local time with no zone, the same convention as
  `indexed_at`, and `null` for a deleted file. Sorted newest first, entries
  with no `mtime` after the dated ones, `doc_path` breaking ties.
- `changes_total`: the uncapped count.
- `changes_truncated`: true when entries were dropped.

All three keys are present on every success shape: a full index (every file is
`new`), an incremental pass, and the "No changes detected" return, which emits
`[]`, `0` and `false` so a caller never branches on presence.

**The list is capped at 50 (`CHANGES_CAP`), and the cap was settled before
merge on purpose.** The first version of the PR returned every file. Measured
on this repository, 315 files on a full index: `changes` was 39,755 bytes of a
41,129-byte response. With the cap the same response is 7,673 bytes. The same
response already caps `files` at 20 for the same reason, and on a full index
the list tells the caller nothing per file, since every entry is `new`. A
field that ships on 1.x returning everything cannot later start returning 50
without changing behaviour for whoever read it as complete, so the bound had
to arrive with the field.

The cap is a plain head cut and deleted entries sort last, so deletions are
dropped first. The `new` / `changed` / `deleted` counts are the authority, not
the length of `changes`; the tool description says so where an agent reads it.

Internal: `discover_doc_files` returns a fourth value, the mtimes it already
read, and `_resolve_explicit_paths` returns them as a fourth value too. Both
are module-level helpers in `tools/index_local.py` with no callers outside it;
`tools/index_repo.py` has a function of the same name that is a different
function and is unchanged. No tool, schema, storage or `INDEX_VERSION` change;
every existing `index_local` response key is still present, asserted per shape
in `tests/test_file_recency.py` (8). `index_repo` and `index_file` responses
are unchanged.

## [1.141.0] - 2026-09-17 - the snapshot moves to the event that can deliver it

### Fixed - #131: the PreCompact snapshot went into a field Claude Code discards

`hook-precompact` built a cwd-focused snapshot of the indexed doc repos and
wrote it as a top-level `systemMessage`. PreCompact has no
`hookSpecificOutput.additionalContext`, and Claude Code discards a PreCompact
hook's `systemMessage`, so from 1.73.0 through 1.140.0 the snapshot was
computed on every compaction and received by nobody. Found while fixing #129,
which was the same class of defect on PreToolUse; split out because the
remedy here is a new hook, not a channel change.

**New `hook-sessionstart` subcommand and a `SessionStart` hook entry with
matcher `compact|resume|fork`.** On those sources it builds the same snapshot
`hook-precompact` used to build (same `cwd` focus, same path-safety from #66)
and emits it as `additionalContext`, the one channel an exit-0 hook has to the
model. On `startup` and `clear` it stays silent: a fresh session has no prior
doc state, and injecting the snapshot there would present unrelated repos as
current focus. Shape and source gate match jcodemunch-mcp's `run_sessionstart`.

⚠ **`hook-precompact` STAYS, as a silent no-op.** Every `settings.json` an
earlier `init` wrote names it, and removing the subcommand would turn each
compaction into a hook error on every existing install. It drains stdin and
exits 0. ⚠ **Existing installs need `jdocmunch-mcp init` re-run** to gain the
SessionStart entry; the merge adds it beside the PreCompact one and leaves
everything else untouched. A test pins that path.

`tests/test_jdoc_131_sessionstart_snapshot.py` (16): the three sources
inject, five non-sources are silent, malformed stdin and a snapshot exception
never block, PreCompact writes nothing, the re-run `init` path, CLI dispatch,
and a source-level ratchet that no hook handler names `systemMessage`.
Ratchet proven non-vacuous with the 1.140.0 line restored: 2 of 16 fail.
Three existing tests moved from `run_precompact` to `run_sessionstart`.

No tool, schema or INDEX_VERSION change. One new CLI subcommand, one new hook
entry from `init`. Suite **2756 / 6** locally, **2751 / 11** under the
CI-equivalent sync; `ruff check src/` clean.

## [1.140.0] - 2026-09-17 - a hint nobody received, and a candidate budget spent on the weakest word

⚠ The tracker numbers here are jdocmunch's own: issue #129 (mimosel) and
PR #130 (whakomatic). The `#129` / `#130` headings under 1.138.0 below are
jcodemunch-side finding numbers and refer to different work.

### Fixed - #129: the PreToolUse hint was written to stderr, so Claude never saw it

`hook-pretooluse` intercepts a full-file `Read` on a large doc file and prints
a steering hint ("prefer `search_sections` + `get_section`"). From 1.66.3
through 1.139.1 that hint went to **stderr with exit 0**. Claude Code sends an
exit-0 hook's stderr to the debug log only. The docstring said the text was
"directing Claude"; it was directing nobody, and registering the hook cost an
interpreter start per matching `Read` for no effect.

The hint is now emitted as `hookSpecificOutput.additionalContext` JSON on
stdout, the one channel an exit-0 PreToolUse hook has to the model. Plain
stdout would not have worked either: only prompt- and session-class events
feed plain stdout back as context. A top-level `systemMessage` surfaces to the
user. jcodemunch-mcp already documents all three in its hook module header,
and its `_emit_additional_context` is the shape ported here.

⚠⚠ **A hook that exits 0 has exactly one model-facing channel per event, and
the channel is not the same for every event.** Reported by @mimosel with the
documentation quote, the failing line, the sibling's fix and the version range.
The fix is theirs; the commit is ours because the report arrived with no PR.

⚠ The hint stays advisory. A `permissionDecision: deny` would reach the model
too, and would break Read-before-Edit.

**Sibling checked and NOT fixed here: `hook-precompact` has the same defect**
with a different shape. It writes `{"systemMessage": ...}` on PreCompact, an
event that has no `additionalContext` and discards `systemMessage`. Filed as
#131; the remedy is a `SessionStart` hook on `source=compact`, which is new
wiring, not a one-line channel change.

`tests/test_jdoc_129_hint_channel.py` (6): the JSON shape, nothing on stderr,
no deny, and a source-level ratchet against `print(..., file=sys.stderr)` in
`run_pretooluse`. Ratchet proven non-vacuous: with the stderr print put back,
2 of 6 fail. Three existing `test_hooks.py` assertions moved from `.err` to the
parsed `additionalContext`.

### Fixed - #130: Stage-A candidate pruning admitted the most common query term first (@whakomatic)

`PostingIndex.candidates` walked query terms in the order typed and returned
the moment it held `MAX_CANDIDATES` (200) ids. On a corpus where one term's
posting list exceeds the cap, that term filled every slot before any other
term was consulted, so the one section carrying the rare, identifying terms
never reached BM25 at all. BM25 can only re-rank what Stage A admitted; the
section did not rank low, it was absent. Measured by the contributor on a
4,970-section index: "body relative absolute" missed the target entirely,
"relative absolute body" put it at rank 1, and across 60 targets the hit rate
was 0% with the common word leading and 100% with it trailing.

Postings are now admitted **rarest term first**, ties broken on the term so
the order is total. Whole lists are taken while they fit; the first list that
overflows fills the remaining room via `heapq.nsmallest` and the loop stops,
since every later term is at least as common. The `nsmallest` fill also removes
a hash-seed dependence that was already there: the old set iteration could
return different candidates in two processes for the same query.

⚠ **Raising the cap is not the alternative.** In query order the cap must
exceed the document frequency of the most common word a user might type, and
that grows with the corpus. Below the line the target is never admitted, above
it always is, so it was an ordering defect, not a budget one.

⚠ **The replay gate could not see it.** The self-fixture has 570 sections and
its most frequent term appears in 105, well under the cap, so old and new code
admit identical candidates there. The regression tests build a 500-section
corpus so one term overflows.

Known limitation, from the PR: after an overflow the loop stops, so a longer
list that overlaps the admitted set heavily is skipped even if it would have
fitted. Ordering by marginal gain is a separate change.

`tests/test_prune_rarest_first.py` (6), including a three-interpreter
`PYTHONHASHSEED` determinism check, which an in-process loop cannot express
because the seed is fixed before the test body runs.

Suite **2739 / 6** locally, **2734 / 11** under the CI-equivalent sync; `ruff check src/` clean. No tool,
schema or INDEX_VERSION change. `search_sections` results can change on
corpora where a query term's document frequency exceeds 200: sections that were
previously never scored now are.

## [1.139.1] - 2026-09-01 - the Sonnet rate was written for a date that never arrived

### Fixed - the Sonnet rate in `PRICING` was written for a date that never arrived

`token_tracker.PRICING["claude_sonnet"]` was `$3.00 / 1M` input tokens. Claude
Sonnet 5 is **$2.00 / 1M** and always has been: it launched at $2.00 with an
increase to $3.00 scheduled for 2026-09-01, and Anthropic cancelled that
increase the day before it would have applied. $3.00 is the superseded Sonnet
4.6's rate, which the line's comment ("Claude Sonnet 5 / 4.6") conflated with
Sonnet 5's.

⚠⚠ **A constant written for a FUTURE date is wrong for the whole interval
before it, and reads identically to a stale one.** The table's header said "As
of 2026-06-24", which made the value look checked. It was wrong on that date
too.

⚠ **A key that names a FAMILY inherits whichever member's price someone last
looked at.** Three of the four keys are family names; each comment now names
the one model its rate belongs to. The **keys are unchanged** - `claude_sonnet`
is emitted verbatim in the `cost_avoided` block of every retrieval response, so
renaming it would be a wire change on 1.x.

Verified 2026-09-01 against the Model pricing table's *Base Input Tokens*
column at <https://platform.claude.com/docs/en/about-claude/pricing>, including
the note recording that the scheduled increase "will not occur". ⚠ **Re-read
the source page, not another copy of the table** - four copies of this rate
exist across the suite and they agreed with each other while being wrong
together, which is why nothing caught it.

⚠ **`gpt5_latest` is untouched.** It is not an Anthropic model, no source was
consulted for it, and it is pinned at the value it shipped with so that a drift
is visible - not because $10.00 was verified.

`TOKEN_SAVINGS.md` published the same rate plus two figures derived from it
(`0.0055` / `0.2830` in the worked `_meta` example); both were recomputed.

### Added - value pins for the pricing table

`tests/test_pricing_rates.py` (4). The only prior reference to `PRICING` was a
key-presence check (`tests/test_storage.py:259`), so no test pinned any value
and a wrong rate could sit here indefinitely. The expected prices are
**restated** from the source page rather than imported from the module - a pin
that reads the value it checks asserts nothing. Proven non-vacuous: with the
$3.00 put back, 3 of the 4 fail.

## [1.139.0] - 2026-08-30 - A token count with no time basis, and a tier that is not a lever

### Fixed - `schema_tokens_avoided` shipped a count with no time basis

`get_session_stats`'s `tool_surface` block reported `schema_tokens_avoided`
beside `schema_tokens_visible` / `schema_tokens_catalog` with nothing saying
over what interval. A reader supplies the missing basis, and supplies the wrong
one: **per request**.

⚠⚠ **The tool-schema block is stable across requests**, so it is paid at full
rate roughly once per cache lifetime and at cache-read rates (~0.1x) thereafter.
jcodemunch-mcp measured **86% of baseline input cached** (1,938,176 of 2,247,575
tokens, `benchmarks/codex_surface/`) and states in its own words that the
"N tokens in every request" framing is wrong - *and that the repository said
exactly that before measuring*. Read per-request, the field overstated the cost
impact by roughly an order of magnitude, **in the direction that flatters us.**

The response now carries `schema_tokens_basis` and `schema_tokens_basis_note`
beside every count. ⚠ **The arithmetic is untouched, deliberately.** The count
answers a real question - how much payload the surface carries - and a silently
discounted one answers neither that nor the cost question. Same rule as
`analyze_perf`'s raw `hit_rate` kept beside `hit_rate_basis`. Additive keys
only; no existing key changed meaning.

⚠ **The constants live in ONE module** (`schema_basis.py`) and are imported. A
second copy that agrees today is what makes a later divergence invisible.

⚠⚠ **Ported from jcodemunch-mcp 1.108.312. Its SIBLING release, 1.108.311, was
deliberately NOT ported**: that one refuses a mid-session tool-tier switch that
cannot repay the prompt cache it invalidates, and the defect cannot occur here -
`JDOCMUNCH_TOOL_PROFILE` is read at startup and there is no runtime switch, so
there is no invalidation to price. Porting the gate would be machinery for a
mechanism we do not have. A ratchet fails the day a
`notifications/tools/list_changed` appears in `src/` without a pricing helper
beside it, and names the module to port from. **Proven non-vacuous by adding the
forbidden call and watching it fire** - it is the one new test that passes
against the unfixed tree, so it is the one that needed proving.

⚠ **jdatamunch-mcp still ships the field unbased** as of 2026-08-30, checked and
not fixed from this session.

### Added - the tool-profile tiers are measured, and `standard` is not a token lever

`benchmarks/tool_surface/` - a regenerable harness plus its JSON artifact. It
reads the tier lists **live from `server._build_tools_list`**, the same function
`list_tools` returns, and weighs them with the server's own `_schema_weight`.

⚠⚠ **Weigh what the client RECEIVES, not the catalog filtered by the tier
bundle.** jcodemunch's first attempt did the latter and was wrong by three tools
in every tier: it kept a hidden tool set and dropped force-included ones,
pricing a surface no client is ever sent. Here `_ALWAYS_PRESENT_TOOLS` and
`JDOCMUNCH_DISABLED_TOOLS` both change the answer and only the builder knows it.

Measured at 64 tools / 13,252 schema tokens: **`core` drops 62.08% of the
payload (49 tools). `standard` drops 9.39% (8 tools)** - `analyze_perf`,
`check_embedding_drift`, `find_endpoint`, `find_operations_using_schema`,
`get_schema_graph`, `get_session_stats`, `list_endpoints_by_tag`,
`tune_weights`, i.e. the whole OpenAPI query surface for a tenth of the payload.
jcm's `standard` measured 9 of 91 tools and 6.7%; the shape is the same in both.

⚠ **`standard` stays and is documented, not deleted.** Removing a shipped
profile breaks an existing 1.x config. But a setting that implies a saving it
does not deliver is the same defect class as an unstated basis, so the config
comment now says what it is: a scope choice, not a token lever. Choose `core`
for that.

⚠ `list_tools`, the meter and the benchmark now share one builder and one
weigher; the closure inside `_tool_surface_stats` is gone. `_filter_tools`
takes a `profile_override` so a tier can be priced **without switching to it** -
answering a question about a surface must not mutate the session's.

`tests/test_schema_tokens_basis.py` (9). **8 of the 9 were run against the
unfixed tree and failed there**; the ninth is the ratchet described above.

### Changed - the brief rotates, and three of its claims are now bound to what they describe

No version bump: documentation and tests only, no `src/` change.

**`CLAUDE.md` 122,832 -> 61,332 chars.** 31 dated `## vX.Y.Z` sections had grown
to **74.7% of the file** (91,699 chars) against a 130,000 budget. The three
newest stay; v1.116.0 through v1.135.0 moved VERBATIM into
`docs/CLAUDE-history.md`.

⚠⚠ **The lever was real and the proposed remedy was wrong.** The brief driving
this work said to create a root-level `ISSUE-HISTORY.md`, copying
jcodemunch-mcp. **That is the specific mistake `tests/test_claude_md_size.py`
exists to stop**, and it says so in its own docstring: the replay self-fixture
indexes `repo_path: "."`, and `CLAUDE.md` and `docs/CLAUDE-history.md` are both
in its `extra_ignore_patterns`. A new root-level path would move ~74KB of
tool-keyword-dense release prose back into the retrieval corpus and re-break the
same three CHANGELOG goldens - measured once at nDCG 0.906 against a 0.95 gate
with recall still 1.0. The rotation target was already established and already
existed; only the rotation itself was overdue.

⚠⚠ **Four standing operational rules were orphaned under a DATED heading and
would have rotated away with it.** The `tests/`-ships-in-the-sdist warning, the
gitignored-`uv.lock` note, the numpy-is-dev-only rule and the CI-reproduce
command all sat inside `## v1.137.0`. **A standing rule filed under a dated
heading has an expiry date nobody chose.** They now live in a new
`## Standing operational notes (jdoc-specific)` section, and a
`## Lessons from rotated entries` section carries what the other 28 entries
earned, each naming the version whose evidence is in the archive.

### Fixed - the documented CI-reproduce command did not build CI's environment

`CLAUDE.md` told a human to reproduce CI with `uv run --python 3.13 python -m
pytest tests/ -q`. **There is no sync in that command**, so it ran against
whatever `.venv` happened to hold - it inherited a state it did not create,
while `.github/workflows/test.yml` installs with `uv sync --group dev` first.

⚠⚠ jcm shipped this exact command and measured what it costs: the run came back
**exit 0 with the totals reconciling exactly** while `passed` fell 8,721 to
8,634 and `skipped` rose 19 to 124 - **105 tests silently did not execute**.
Exit code and total were both "green". **Read the SKIP count.**

⚠ **jcm's command is NOT the fix here.** Its `uv sync --locked --group dev
--extra watch` fails in this repo: `uv.lock` is gitignored so `--locked` cannot
work, and there is no `watch` extra. The documented command is now
`uv sync --group dev --python 3.13` then `uv run --python 3.13 pytest tests/ -q`.

### Added - three claims that only lived in a gitignored, machine-local skill

The full release checklist lives in the `release` skill, which is **gitignored
and therefore machine-local**. A fresh clone, another box, or a session without
it loaded has none of it. Two items are restated in `CLAUDE.md` because each has
already cost an incident:

- **Read CI for the pushed SHA BEFORE any irreversible step.** ⚠⚠ This matters
  more here than anywhere else in the suite: jdatamunch auto-releases behind a
  `workflow_run` gate requiring Tests to have passed, and **jdoc has no release
  workflow at all**, so every irreversible step is taken by a human who can take
  it against a red build. Four consecutive jcm releases were published, tagged
  and PyPI-uploaded on a red lint nobody read.
- **The MCP registry's rows are nested** - `{server: {...}, _meta: {...}}`, with
  `isLatest` under `_meta`. A flat `row["name"]` read returns ZERO rows on a
  publish that completely succeeded, and unlike the known paging trap it
  **survives `&limit=100`**, so the documented remedy does not help and the
  symptom is indistinguishable from failure. **A zero-row read is never grounds
  to re-publish.** Read-after-write lag is real; absence is not evidence of
  failure.

The header test command now matches the suite rule (`python -m pytest`, not a
bare `pytest` shim), with the reason stated rather than the form asserted.

### Added - `tests/test_brief_bindings.py` (14)

Prose is what drifted, so the durable half is bindings, not better prose. Each
asserts a PROPERTY that survives a rewording: the documented reproduce command
carries the same sync flags as `test.yml` and never `--locked`; the brief says
to read CI before the irreversible steps; it carries the nested-row warning and
the do-not-re-publish rule; at most three dated sections remain; and every dated
heading present at the previous commit now lives in **exactly one** of
`CLAUDE.md` and `docs/CLAUDE-history.md` - not zero, not both.

⚠ **Seven were seen RED against the unfixed file before any edit.** ⚠⚠ Three of
them were then found to be wrong BY THEMSELVES rather than by review, which is
the argument for writing them first: one asserted `"packages" in brief` and
passed against the unfixed file by matching `site-packages`; one anchored on the
literal phrase `reproduce CI with` and broke when the fix reworded it; one took
the FIRST `reproduce CI` in the file and had it stolen by a cross-reference
added in the same session. **A binding that passes for the wrong reason reports
the hole as covered.**


## [1.138.0] - 2026-08-29 - A two-channel fusion reported over one channel counted twice, and a 1.25 MB document on the floor

Four findings, all reported from OUTSIDE this repo while doc-indexing
`jcodemunch-mcp` from a jcodemunch session. The tracker was clean when the work
started (0 open issues, 0 open PRs, re-verified rather than trusted).

### #129 - `find_similar_sections` scored summaries and called them bodies

The tool advertised a fusion of "title + body lexical Jaccard". **It had no body
channel.** `body_text = sec.get("summary")` was unconditional, and under
`index_local(use_ai_summaries=False)` a summary IS the heading text - documented
in the tool's own schema. So `body_tokens == title_tokens`, and the
no-embeddings score `0.70 * body_jac + 0.30 * title_jac` was **one input
weighted against itself**.

⚠⚠ **The interesting part is not that a score was wrong. It is that a
two-channel fusion was reported over one channel counted twice**, with a
`dominant_signal` naming which of the two channels won. Any two sections
sharing a heading name scored exactly 1.0 and came back `near_duplicate`.
Measured on a 955-section corpus: **8 of 8 clusters were that artifact** - four
files with an `Architecture` heading, two with `Watch mode`. Ground truth on one
such "identical" pair: 1,105 bytes of ASCII sequence diagram against a
`> **Version note:**` paragraph.

⚠ **The tool's own diff output was the tell it could not read.** Every variant
returned `body_unique_a: []` AND `body_unique_b: []`. "No unique content on
either side" is indistinguishable from "I did not read either side", and two
sections with different byte ranges cannot be both.

**The body channel now reads the section's actual bytes.** The cost was measured
rather than assumed, because the comment being deleted named a real tradeoff:
reading every examined body costs **0.24 s** at the default 1000-section cap
(2.5 s for all 9,507). Deferring the read until after the title pre-filter - the
obvious optimisation - saves **~6%**, because 899 of 955 sections survive into
some pair on a doc set with repetitive headings. Not worth two-phase scoring.

⚠⚠ **A pair whose body adds nothing beyond its own title is `title_only` and can
never be `near_duplicate`.** This is the fail-closed half, and it is what
protects the case where bytes genuinely cannot be read.

⚠⚠ **An "all pairs were title_only" cap does NOT close it, and the corpus proved
that.** Union-find merges transitively, so two empty `## Architecture` stubs
(title_only, score 1.0) join a cluster holding two real, unrelated Architecture
sections. The cluster then contains a body-bearing pair, passes an all-pairs
test, and takes its 1.0 from the pair that read nothing. The verdict now rests
on **`evidence_max_score`** - the best pair that actually compared bodies.
Reported `max_score` is unchanged, so the two numbers together show exactly what
happened: that cluster now reads `max_score: 1.0`, `evidence_max_score: 0.3406`,
`overlapping_topic`.

⚠ The `title_only` refusal is scoped to the lexical-only path deliberately. When
cosine is available the fusion has a channel that did not come from the title,
and refusing there would suppress genuine duplicates the embedding channel
found. Pinned by a test so the scope is not "simplified" away.

⚠ **The sibling was checked and is CLEAN.** `search_sections(dedupe=true)`
consumes the v1.34 cluster sidecar from `retrieval/dedup.py`, which reads real
`content`. The defect did not reach ranked search results.

New response keys (additive, 1.x-safe): `signal` on clusters and variants,
`evidence_max_score` on clusters, `body_signal` inside `differs_by`,
`body_sources` and `title_only_pairs` in `_meta`. The MCP tool description no
longer advertises a channel the code does not have, and
`tests/test_jdoc_129_body_channel.py` binds the description to the behaviour.

⚠⚠ **Both this file's fixtures and the pre-existing
`tests/test_find_similar_sections.py` now PIN `use_embeddings=False`.** They left
it at `"auto"`, which turns embeddings on whenever an offline provider happens to
be installed - so a dev box with fastembed ran a different program from CI, which
installs neither. Measured: with `"auto"` the two empty-stub sections came back
at **cosine 1.0** and the guard under test never fired. The v1.137.1 lesson, one
release later, in a different file.

### #130 - the best retrieval target in the corpus was silently dropped

`jcodemunch-mcp`'s `CHANGELOG.md` is **1,252,519 bytes** and was **not in the
index at all**. Not gitignored, no error: `index_local` returned
`file_count: 124`, `success: true` and `truncated: false`.

`DEFAULT_MAX_FILE_SIZE` was **500 KB**. The skip was counted, and
`coverage.skip_counts` was PERSISTED with the index - **and the response carried
none of it.**

⚠⚠ **A count computed and withheld at the one moment the caller could act on it
is the same defect as not computing it.** `truncated` refers only to the
`max_files` cap, so it was answering a different question truthfully while the
caller read it as "did I get everything".

**Two halves, and the disclosure is the one that generalises** - it covers every
future oversize file rather than this one:

- `skip_counts`, `skipped_paths` and `coverage_complete` are now on the response.
  ⚠ `truncated` KEEPS its documented `max_files` meaning; changing what a shipped
  key means is forbidden on 1.x. `coverage_complete` is the field it was being
  misread as.
- ⚠ `coverage_complete` is keyed on **actionable** skips only. `gitignored` and
  `unsupported_extension` fire on every real repo (16 and 900 on this corpus);
  keying on all of them makes it `false` always, and a signal that always fires
  hides the case it exists for.
- ⚠⚠ The disclosure is on **all four** response paths, including
  `"No documentation files found"`. A corpus whose every candidate was dropped
  for size reported that error verbatim - which reads as "there is nothing here"
  when the truth is "there is something here and I refused it", and it is the one
  payload with no `file_count` for a caller to be suspicious of.
- `skipped_paths` names the file. A caller told `oversize: 1` still cannot tell
  which file to go and look at. Capped at 20 per reason; the COUNT stays exact
  and `skipped_paths_truncated` says when the sample is not.

**`DEFAULT_MAX_FILE_SIZE` is now 5 MB, overridable via
`JDOCMUNCH_MAX_FILE_SIZE`.** ⚠ The number is measured: that real 1.25 MB file
parses in **1.03 s** with an **8.3 MB** peak into 1,515 sections at a 565-byte
median, so the parser was never the constraint. ⚠⚠ **The asymmetry is what made
500 KB indefensible, not the absolute value**: the same walk already granted
`OFFICE_MAX_FILE_SIZE = 25 MB` to `.pdf`/`.docx`, so the old rule accepted a
25 MB PowerPoint and refused a 600 KB Markdown file. ⚠ The resolver fails OPEN on
garbage, `0` and negatives - a typo in an env var must not silently shrink a
corpus, which is the failure mode this whole change removes. ⚠ The cap is
resolved at CALL time, not as a default argument, or an env var set after import
would be read and ignored.

Measured end to end on the reported corpus: **9,624 to 11,138 sections**, full
re-index 4.7 s. ⚠ The disclosure immediately surfaced a SECOND skip nobody had
filed - `office_extra_not_installed: 1`, `jcodemunch_whitepaper.pdf` - which had
been persisted and unreported the whole time. That is the generalising half
paying for itself on its first run.

### The sdist allowlist guard, ported

jcm 1.108.305 shipped `relnotes.md` - a scratch copy of release notes - inside a
published sdist, swept up by `git add -A`. **This repo had neither the canary
tests nor the allowlist**; `pyproject.toml` excluded only `.claude/`.

⚠ The canary half proves NAMED bad paths are absent, and a scratch file has no
name to plant a canary under. The allowlist catches the class; the denylist
catches the instance.

`tests/test_sdist_exclusions.py` builds a real sdist and asserts: no canary
survives an excluded path, nothing ships from one, the allowlist covers every
root file, **and the allowlist names nothing that has stopped shipping** - a list
that does not match the artifact is not a guard, and that reverse assertion is
what catches a wholesale copy of jcm's list (which carries `uv.lock`,
`Dockerfile` and two dozen root docs this repo does not have).

⚠ Also a per-member size budget. `tests/infographic.png` - 5.9 MB, referenced by
nothing - was 87% of this source distribution until 1.123.2. It was a TRACKED
file, so exclusion rules and untracked-file scans were both blind to it, and
nothing asserted a size budget. All four guards were proven by putting each
defect back.

⚠⚠ **jdatamunch-mcp was checked and is missing the same guard** - same
`.claude/`-only exclude, no allowlist. Ported there separately.

### Not changed: JSON indexing (investigated, and the obvious remedy is wrong)

The reported corpus indexed **54 `.json` files producing 88.2% of its sections**,
80.8% of the total from `benchmarks/` alone, so a prose search returned rows like
`files_indexed` and `clean_files`.

**General JSON indexing is intended**, established in the code rather than
assumed: `parser/json_parser.py` exists to convert arbitrary JSON to sections,
`.json`/`.jsonc` is a documented supported format, and OpenAPI is a separate
sniffed path that gets richer treatment.

⚠⚠ **A `benchmarks/` skip rule was measured and REJECTED. The directory is the
wrong axis.** Excluding it drops **20 genuine documentation files** -
`METHODOLOGY.md`, `REPRODUCING.md`, `whitepaper.md`, four `README.md`s - to
remove 37 data files. Neither `.gitignore` nor a skip list can separate them,
because the split is by file KIND and not by location. `SKIP_PATTERNS` is also
matched as a path SUBSTRING, so a `benchmarks/` entry would take
`docs/benchmarks/` with it.

⚠ The skip-name authority was checked for the fourth-undeclared-copy problem and
is clean: `tools/_constants.py` holds `SKIP_PATTERNS`, `DOT_DIR_ALLOWLIST` and
`is_skipped_dot_dir`, imported by `index_local` and `index_repo` and defined
nowhere else. `extra_ignore_patterns` remains the mechanism, and it has been
durable across silent re-entry points since #116.

### Tests

`tests/test_jdoc_129_body_channel.py` (20; **11 fail / 9 pass** against the full
pre-fix behaviour, the 9 being controls),
`tests/test_jdoc_130_oversize_disclosure.py` (21; 10 fail with the disclosure
withheld, 10 with the cap restored, 1 with `coverage_complete` keyed on all
reasons), `tests/test_sdist_exclusions.py` (10; each of the four guards proven
against its own defect put back). Suite **2700 passed / 6 skipped** (was
2646/6); `ruff check src/` clean. No INDEX_VERSION or tool-count change.

## [1.137.1] - 2026-08-28 - The equivalence is measured, and five tests were reading site-packages

### The measurement behind 1.137.0's allow-list

`sentence-transformers/all-MiniLM-L6-v2` is on the allow-list because it was
measured, on 2026-08-28, with the tool the allow-list names for the purpose:
`capture_canary` under sentence-transformers 2.5.0 / torch 2.5.1, then
`check_drift` under fastembed 0.8.0 / onnxruntime 1.23.2 against that snapshot.

Over the 16 canary strings, **max drift 6.0e-13** (min cosine
0.9999999999993988) and **max absolute per-component delta 1.9e-07** on 384
dims. That is float32 rounding, not a difference between models. The control
that makes it a measurement of ONNX rather than of torch: after the FastEmbed
pass, `sys.modules` held none of `torch`, `sentence_transformers` or
`transformers`, and `onnxruntime` was loaded.

End to end on a 32-section corpus indexed under sentence-transformers, then
re-indexed with `incremental=False` under FastEmbed: **0 calls to the embedder,
0 texts sent**, no `embedding_rotation` in the response, sidecar header
unchanged at `sentence-transformers` / `all-MiniLM-L6-v2`, coverage 1.0. The
fail-closed half was checked at the same entry point: with
`JDOCMUNCH_FASTEMBED_MODEL=BAAI/bge-small-en-v1.5` the same store discloses
`embedding_rotation ... full_re_embed` and re-embeds all 32 sections.

⚠ One box, one version pair. The numbers say these two runtimes agree here;
they are not a claim about every future release of either, which is why the
allow-list is a list rather than a rule.

### Fixed - five tests pinned half the offline fallback

Adding a second offline provider to auto-detect broke five existing tests that
stub `_sentence_transformers_available` and not `_fastembed_available` - they
pinned half the fallback and read the machine for the other half. Invisible on
CI, which installs neither. A new AST ratchet fails the build when a test pins
one probe and not the other, scoped to functions that actually call
`get_provider_name`/`should_embed` so the jdoc#118 probe tests are not false
positives, with an exemption list carrying reasons. Proven against the defect
put back and against three shapes it must not flag.


## [1.137.0] - 2026-08-28 - FastEmbed, and an alias narrow enough to be safe

Reported by @LuigiNicaPRO ([#126](https://github.com/jgravelle/jdocmunch-mcp/issues/126)).

### Added - FastEmbed as an offline embedding provider

`pip install jdocmunch-mcp[fastembed]` runs `all-MiniLM-L6-v2` through
onnxruntime instead of torch. `JDOCMUNCH_EMBEDDING_PROVIDER=fastembed` selects
it, `JDOCMUNCH_FASTEMBED_MODEL` picks a different model, and auto-detect
prefers it over sentence-transformers when both are installed —
`JDOCMUNCH_EMBEDDING_PROVIDER=sentence-transformers` is the way back.

The reported defect was narrow: `get_provider_name()` is a closed if-chain, so
`fastembed` fell through it to auto-detect and `_PROVIDER_FACTORIES` was
unreachable for the name. A closed chain and a factory map are two lists that
have to agree, and nothing asserted that they did; now something does.

### Fixed - the sidecar alias keys on the MODEL, because the sidecar has no dim backstop

Switching runtimes should not re-embed a corpus that has not changed, so the
reporter proposed normalizing the provider name after `_get_provider()`
resolves — the header keeps saying `sentence-transformers` and the existing
vectors load. Right goal. The problem is that the proposed normalization is
**unconditional**.

`cache.load` matches the header by exact equality on `(provider, model, dim)`,
and `_provider_identity` returns `dim=None` for both offline providers — which
the cache reads as a **wildcard**. So there is nothing underneath a normalized
provider name to catch a mismatch. `JDOCMUNCH_ST_MODEL` is user-settable, so a
blanket rename writes `sentence-transformers` over vectors some other model
produced, `cache.load` then **matches**, the two derivations merge into one
sidecar, and search ranks across both. That is jdoc#111's shape, and it is
worse than the re-embed it avoids: a full re-embed is expensive and
observable, this is cheap and invisible.

So the alias is an explicit allow-list of model ids
(`_FASTEMBED_ST_EQUIVALENT_MODELS`), and it fails closed on every axis — an
unlisted model, a `JDOCMUNCH_ST_MODEL` naming a different model, or an empty
model all keep the `fastembed` provider name and re-embed. A model earns a
place on that list by being measured identical across the two runtimes;
`check_embedding_drift` is the measurement, since a canary captured under one
runtime and re-run under the other reports exactly that.

Two details that look like oversights and are not. The alias writes the
sentence-transformers side's **spelling** (`all-MiniLM-L6-v2` by default), not
the canonical hub id, because the header is an exact string match against a
file that already exists. And the dim stays `None`: every sentence-transformers
sidecar ever written stores `None` there, so an active dim of 384 would compare
unequal and purge the file the alias exists to reuse — the same trap the embed
worker documents.

New `sidecar_identity()` is the single place that resolves the header triple.
`index_local`'s rotation detector reads it too; a reader that skipped the alias
would report a rotation on every index for a corpus that never moved
(jdoc#109).

### Fixed - the model-cache probe reads FastEmbed's cache, not HuggingFace's

`_st_model_is_cached()` probes the HuggingFace hub layout, and jdoc#110's
warmup gate calls it to decide whether a model load would block the MCP
handshake on a download. FastEmbed downloads into its own directory
(`FASTEMBED_CACHE_PATH`, otherwise `<tempdir>/fastembed_cache`), so the HF
probe would answer about a directory FastEmbed does not read: it reports
"cached" for a machine whose HF cache holds the model for torch while FastEmbed
still has to fetch it, and warmup then stalls the handshake — jdoc#110's outage,
which reaches the user as nothing but "connection timed out". A populated HF
cache is deliberately **not** taken as evidence; guessing "cached" is the
harmful guess, and guessing "not cached" costs a deferred load.

### Unchanged, on purpose

The sentence-transformers import probe and the embed worker do not fire for
FastEmbed. Neither one is about embeddings in general; both are about torch.
onnxruntime loads a different DLL set, so jdoc#118's Windows loader deadlock is
an argument here rather than evidence, and probing a package this provider
never imports would suppress a working provider on a machine where
sentence-transformers happens to be broken. If FastEmbed turns out to wedge the
same way on Windows, the worker is the fix and the measurement comes first.

`fastembed` is an optional extra and never a runtime dependency — a lexical
install must not acquire a native runtime it will never call. The first-use
model download is README-disclosed under "Background behavior, fully disclosed"
before shipping, per the PyPI-quarantine rule.

Tests `tests/test_jdoc_126_fastembed_provider.py` (42; **41 fail pre-fix**).
The single both-sides pass is the control that demonstrates the unconditional
alias matching a sidecar it should not. Suite **2646 / 6**; `ruff check src/`
clean. No tool, schema or INDEX_VERSION change.


## [1.136.1] - 2026-08-26 - Unverifiable is not verified

### Fixed - `verify_index` counted a section it could not verify as verified

The hash comparison read:

```python
if expected_hash and actual_hash != expected_hash:
    drift.append(...)
else:
    clean += 1
```

A section with **no stored `content_hash` has nothing to compare against**, so
it fell to the `else` and was counted CLEAN. A caller gating CI on
`drift_count == 0` would read "we checked it and it was fine" where the truth
is "we could not check it" -- inside the one tool whose entire job is to
certify integrity.

⚠⚠ **The accounting invariant could not catch it.** `clean + drift + missing +
error + skipped == section_count` still held, because the section WAS counted,
just in the wrong bucket. A consistency check over totals is blind to a
misfiled row.

Now routed to `skipped` with reason `no_stored_hash`, beside the existing
`empty_byte_range` -- the file already had the right home for "unverifiable by
design" and this case simply was not sent there.

⚠ **LATENT, and recorded as latent rather than sold as a live bug.** Every
shipped producer routes through `compute_content_hash()`, which returns the
sha256 of the empty string rather than `""`, so no parser emits this today.
But `Section.content_hash` DEFAULTS to `""` (`parser/sections.py`) and the
text parsers assign it at the end of a loop, so one producer that returns early
reintroduces it with no symptom. A certifier must not depend on every producer
remembering. `TestTheProducerIsCurrentlyClean` pins that premise: if it ever
fails, this entry is understating the severity.

⚠⚠ `tests/test_verify_index_unhashed.py` runs the **pre-fix module source** for
its non-vacuity pass rather than simulating it. The first draft monkeypatched
`hashlib.sha256` to return `""`, which broke every section at once and drove
`clean_count` to 0 -- it manufactured a different defect and would have passed
as "the guard fires" for the wrong reason.

Found by sweeping jdoc and jdata for the defect class behind jcm v1.108.298
(a check that certifies what it could not observe). jdata's `validate_index`
was clean: it already fails on an unknown `PRAGMA integrity_check` and warns
rather than passes when a checksum cannot be read.

## [1.136.0] - 2026-08-23 - The one string that survives tool deferral

### Added - the one string that survives tool deferral

The MCP `initialize` response now carries an `instructions` string. It did not
before: the transport called `create_initialization_options()` bare, so the
field went out empty and nothing anywhere said so.

The cost is invisible in a normal session and concentrated in a deferred one. A
host over its schema budget sends tool NAMES and withholds the JSONSchemas until
a `ToolSearch`-style lookup fetches them. That is 64 bare strings here,
with none of the descriptions. The spec delivers `instructions` on a separate
track from the tool list, so it arrives whole - in a plain MCP client with no
hooks and no skill listing it is the entire steering budget this server gets.

It does two things, in this order: load the working set in ONE lookup, a round
trip for the session instead of two calls per use, then a decision rule per tool
rather than a feature summary. 909 characters against a 1,000 cap; nothing
proves a longer string survives un-truncated.

### Fixed - `serverInfo` named the SDK's version, not ours

`Server("jdocmunch-mcp")` was constructed with no `version=`, so the SDK filled the
field with its own package version. Every host that displays a server version
displayed the mcp package number instead of 1.135.1.

⚠⚠ **Green tests do not prove the wire carries a real number.**
`__version__` falls back to `"unknown"` when distribution metadata is absent,
which is every `PYTHONPATH=src` run. That fallback is deliberate and older than
this fix: `"unknown"` is an honest could-not-establish, where the SDK's number
was a confident answer about a different package.

### The tests

`tests/test_mcp_instructions.py` binds the prose to the catalog, because prose
is what rots. It fails when the string names a tool the server does not
dispatch, when the `select:` query and the bullet list disagree about what to
load, and - parsing the dispatcher's own AST - when `server.run()` goes back to
a bare `create_initialization_options()`.

⚠⚠ **A handshake that sends nothing raises no error and serves every
request normally, so the only witness is a test.** Each of the three guards was
verified by reintroducing the defect it names and watching it fail, not only by
watching it pass.

⚠ Ported from jcodemunch-mcp v1.108.292. **A setting fixed in one repo of
a suite is fixed in one repo** - both defects were present here, unchanged,
and neither had a symptom anyone could have reported.

## [1.135.1] - 2026-08-20 - The licence became something you can point at

A licensing release, no behaviour change. PyPI published neither `info.license`
nor `info.license_expression` for this package, so an organisation with a
commercial licence had nothing to allowlist — not a wrong identifier, no
identifier. It has one from this version.

### The aside came out of the LICENSE

`He's kinda full of himself.` sat inside condition 2, in the middle of the
derivation-and-attribution obligation. It stays in jCodeMunch's README, where it
reads as the author's voice; a licence is the document a customer's counsel reads
before allowlisting, and a joke inside an operative clause makes a reader stop
and work out whether it is operative.

⚠ **Editorial, and deliberately so.** It grants and removes nothing, so the
licence version and the identifier are untouched — a downstream allowlist on
this identifier is not churned. jcodemunch-mcp #521 pins that distinction with a
digest; these files state no licence version yet, so the same routing is a
convention here rather than a check.

### PyPI published no license identifier at all (#122, @marcelruhf)

`pyproject.toml` had no `license` key, so PyPI left `info.license` and
`info.license_expression` empty and a commercial user could not allowlist us
by identifier. Packaging metadata is PEP 639 now:
`license = "LicenseRef-jDocMunch-Dual-Use"` plus
`license-files = ["LICENSE"]`.

The LICENSE file still ships, at `dist-info/licenses/LICENSE` in the wheel.

⚠ **PyPI metadata is immutable per version, so 1.135.1 is where this starts.**
Every version up to and including 1.135.0 keeps empty licence fields, permanently.

⚠⚠ **The report named one surface and the licence is declared on three.**
`.claude-plugin/plugin.json` and the mcpb manifest both said
`LicenseRef-Dual-Use` — no product prefix — so an allowlist keyed on the
identifier still needed two entries. That is the reported defect one surface
over, and fixing only what was reported would have left it. Both now name the
same identifier, and the mcpb generator DERIVES it from `pyproject.toml` rather
than carrying its own copy, which is how the two spellings drifted apart to
begin with.

⚠ **LICENSE has no Version line, so the identifier has no version suffix.**
jcodemunch-mcp #518 pins the suffix to LICENSE's `Version X.Y` so 1.2 cannot
ship under 1.1's identifier. The same ratchet is here: if a Version line
appears without a matching suffix (or the reverse), the build fails.
`tests/test_license_identifier_agreement.py` is that pin.

## [1.135.0] - 2026-08-18 - list_repos stops parsing the files it throws away

`list_repos` globbed `*/*.json` and excluded only `_`-prefixed files and
`.summary.json`, so it opened and json-parsed every `.terms.json`,
`.related.json`, `.boilerplate.json` and `.duplicates.json` sidecar in the
store, then discarded each one for lacking primary-index fields. Reported by
@rknighton ([#121](https://github.com/jgravelle/jdocmunch-mcp/issues/121)) with
a controlled 75-index comparison: adding only the 300 auxiliary sidecars owned
by those same indexes moved the median from 2,044.2 ms to 3,459.5 ms with
non-overlapping ranges, and 300 extra parses. This is a documented first-call
hot path, also hit by the PreCompact snapshot hook.

⚠⚠ **The filter is keyed on the SIDECAR SUFFIX, not on whether a primary index
sits beside it, and the reporter is the reason.** Keying on the primary fixes
the live case and leaves the worse one alone: a store that lost an index to a
pre-1.108.0 `delete_index` still carries all four of its sidecars, and those
were being parsed in full to return no row at all. Their store held 1,093 such
files — **2.0 GB opened on every call to produce nothing**, of which
`.related.json` was 98.3% and a single file was 1.24 GB. Their reproduction
ships both arrangements for exactly this reason.

⚠ **The counts are the assertion, not the rows.** The primary-absent case
returns zero repositories before and after, so a row-count test passes against
the unfixed code. The regression tests patch `json.load` and assert on what was
opened.

⚠ **Repo names may contain dots** (`is_safe_path_component` allows
`[A-Za-z0-9._-]`), so a repo genuinely named `api.related` writes its PRIMARY
monolith to `api.related.json` — a bare suffix test would have quietly removed
it from the listing, trading a performance fix for a repo that stopped
existing. A candidate that looks like a sidecar is readmitted when it has its
own `.summary.json`: every index saved since jdoc#77 writes one, and nothing
anywhere writes a summary beside a real sidecar. One `stat`, no parse.
⚠ A pre-jdoc#77 legacy index whose name ends in a sidecar suffix has no summary
to vouch for it and is not listed — recorded rather than solved, because the
only way to tell it from an orphaned sidecar is to open the file, which is the
cost being removed.

⚠⚠ **The suffix tuple existed in three hand-copied places and the copy that
mattered was never written at all.** `delete_index` had one, `_leftover_artifacts`
had another, `list_repos` had none — which IS #121. Now one
`INDEX_OWNED_SIDECAR_SUFFIXES` in `storage/doc_store.py`, read by all three,
with a test that derives each suffix from the module that WRITES it and fails
if one is missing. A fifth sidecar cannot be added without joining the list.

⚠ One test asserts each suffix **alone**, with no siblings beside it. A filter
that reasoned from the sidecar set (`.related` is a sidecar because `.terms`
sits next to it) would pass every other test here and then parse that 1.24 GB
file once its peers were cleaned up by hand.

Measured locally on a synthetic 40-index store, 23.1 MB of which 22.8 MB is
`.related.json` — **not** the reporter's fixture, which is private: json loads
200 → 40, median 188.9 ms → 8.0 ms over 5 runs. The ratio is a property of that
store's sidecar bytes, so take the load counts as the durable claim and the
milliseconds as an illustration.

Tests `tests/test_jdoc_121_list_repos_sidecars.py` (13). ⚠ The file cannot
IMPORT pre-fix, so non-vacuity used a behaviour-only subset: **9 fail / 1
pass**, the pass being the `_`-prefix control. Suite **2582 / 6**;
`ruff check src/` clean. No tool, schema or INDEX_VERSION change.

## [1.134.1] - 2026-08-16 - The tag attests the artifact

Provenance repair. No code change, no behavior change, nothing to act on if you
are already running 1.134.0.

1.134.0 was built from a working tree that carried uncommitted tool-description
edits from a concurrent editing session, so the published package did not match
the `v1.134.0` tag. **The delta was the `description=` text of 20 tools** — no
schema change, no code. Verified two ways: every shipped module diffed against
the tag, and only `server.py` differed at all; then both versions of `server.py`
compared with every description value stripped, which produced zero differences.

⚠ Corrected after 1.134.1 shipped: this entry first said "12 `description=`
strings across ten tools". That figure came from counting changed LINES — a
multi-line description contributes one changed line and its continuations
contribute none, so it undercounted both numbers. The description-only finding
was re-verified and stands; only the count was wrong.

PyPI cannot be re-uploaded, so the fix is forward: those descriptions are now
committed, and 1.134.1 is built from a clean worktree. **1.134.1 is byte-equal to
the 1.134.0 that shipped**, plus the version bump — the point is that this time
the tag attests it. Nothing an existing user has is revoked, which is why the
descriptions were carried forward rather than reverted to the tag.

The improved descriptions are additive prose on `doc_list_repos`,
`doc_index_repo`, `list_docs`, `get_index_overview`, `get_sections`,
`get_section_excerpts`, `get_document_outline`, `get_backlinks`,
`get_orphan_sections` and `get_watch_status` — each saying what the tool does
*not* cover, so an agent stops inferring coverage the tool never had.

⚠ The build reads the WORKING TREE, not `HEAD`. A shared checkout with a second
session live in it is not a release-safe build directory. This release was built
from a dedicated `git worktree`, which is the standing remedy and was not applied
to 1.134.0.

### Twenty tools that never named a boundary

The descriptions above were not an accident of content, only of timing. They are
the jdocmunch share of a suite-wide pass against the tool-description rubric in
[arXiv:2602.14878](https://arxiv.org/abs/2602.14878) (Hasan, Li, Rajbahadur, Adams
& Hassan, Queen's University), which scored 856 tools across 103 MCP servers and
found 97.1% carrying at least one description smell. Method, both scoring frames,
and the before/after numbers live in jcodemunch-mcp under
`benchmarks/description_smells/`.

Across the three servers, 99 of 194 tools carried the Unstated Limitation smell:
they never said what they do not return, when they refuse, or when an empty result
means "nothing matched" rather than "nothing is indexed". jdocmunch was flagged on
35 tools, of which 19 were real gaps and the rest were phrasing the scanner failed
to match. Those 19 got a clause each, and `doc_list_repos` was rewritten outright
from a single sentence, which is the twenty above.

Every clause is grounded in the tool's own behaviour rather than written to satisfy
the rubric. `delete_index` now says it never touches your source documents and that
there is no undo. `get_section` says nested child sections are not included, which
is the difference between a thin answer and a wrong one. `doc_health_radar` says it
grades the index and not the prose, because none of its six axes read the writing.
`get_orphan_sections` says inbound links are counted across indexed docs only, so a
link from code does not rescue a section.

## [1.134.0] - 2026-08-16 - The installed watcher runs the flags you chose

[#120](https://github.com/jgravelle/jdocmunch-mcp/issues/120), reported by
@williamblair333. `watch --no-ai-summaries` worked in the foreground;
`watch-install` wrapped that same daemon and could not pass it through, because
its parser took no arguments and `_exec_cmd()` was a constant. So a corpus
indexed with `--no-ai-summaries` regained summaries the first time the installed
watcher touched it — no prompt, no log line.

`watch-install` now takes `watch`'s flags, `--no-ai-summaries` and `--quiet`,
under the same spellings, and threads them into the argv on all three platforms.
One source of truth for what the daemon does, whether it runs in the foreground
or at login.

The asymmetry underneath is what made this bite. `index-local`'s file exclusions
persist as `corpus_shape_patterns` and a later refresh that omits them inherits
them ([#116](https://github.com/jgravelle/jdocmunch-mcp/issues/116));
`use_ai_summaries` has no such persistence and is a per-call argument, so the
watcher's default answered a question the user had already answered.

**The hand-edit is still reverted, and that part is deliberate.** Every installer
rewrites its whole service definition, which is why the reporter's `systemctl
edit --full` did not survive an upgrade. Merging a user's argv with a generated
one makes what the service runs unpredictable, so the rewrite stays — but
`watch-install` now reports the definition it replaced, on stdout as
`replaced_exec` and in words on stderr. The revert was the smaller half of the
complaint; the silence was the rest of it.

Also disclosed: the README's background-behavior section now describes the login
service itself — what it runs, which flags it carries, where it logs, and how to
remove it. It previously covered the embedding child process and said only that
`watch-install` registers a service when you run it.

⚠ Reading the installed definition back is comparison-only and fails quiet. A
`schtasks` reading in a non-English display language, an unreadable plist, or a
missing unit all report nothing rather than guessing — a false "we overwrote your
customisation" is worse than no warning.

Tests `tests/test_jdoc_120_watch_install_flags.py` (30; **22 fail pre-fix**, 8
controls pass both sides). One of those controls earned its place: the first cut
split `ExecStart` back into an argv with `shlex.split`, which eats backslashes in
POSIX mode, so an interpreter path containing one never round-tripped and every
re-install claimed a customisation nobody had made. Suite **2569 / 6**;
`ruff check src/` clean. Additive, no INDEX_VERSION or tool-count change.

## [1.133.0] - 2026-08-13 - The embedding import leaves the server, and the choice goes with it

[#118](https://github.com/jgravelle/jdocmunch-mcp/issues/118) closed properly.
`sentence-transformers` now loads in a **child process**, on by default.

v1.132.0 shipped a switch, not a fix, and said so: the import was either on the
main thread (a cold `torch` load measured **73.77 s**, past a client's 30 s
connect timeout) or on a background thread (Windows loader lock, wedged
indefinitely). Both contracts cannot hold in one process — so the process was
the thing to change. The import now runs concurrently with the live server
**and** alone in its own loader, which makes backgrounding safe again.

**The default is the fix.** Leaving the worker opt-in would have added a third
switch to a pile of two and left the user picking between outages, which is the
defect restated as configuration. `JDOCMUNCH_EMBED_WORKER=0` opts out;
`JDOCMUNCH_PRELOAD_EMBEDDINGS=1` still selects v1.132.0's main-thread import for
anyone who chose it.

Measured here (deltas, not absolutes): `initialize` with the worker is
**indistinguishable from the in-process default** — +0.04 s across three runs,
inside run-to-run noise — against **+5.6 s** for the v1.132.0 preload; 1000 sections embed in **1.72 s**
through the pipe against **1.64 s** in-process. The handshake cost is a spawn,
not an import, so it does not grow on a healthy install.

**What crosses the boundary is one method**, `embed_texts`. Provider detection,
the HuggingFace-cache probe, cache keys, the sidecar, identity headers and
rotation detection all need no import and stay in the server. numpy stays too —
`doc_store` and `related_persist` use it to *score*, and a section matrix down a
pipe per query would be absurd; the existing numpy preload still covers them.
The server now loads numpy and nothing else native.

Details that are load-bearing rather than incidental:

- **A spawn failure falls back to the in-process provider.** Without that,
  defaulting the worker on would silently remove semantic search from machines
  with an unusual `sys.executable` — a new defect traded for the old one. A
  child that dies *later* does not fall back, because by then the machine has
  proven it can spawn and importing the stack into a running server would trade
  a degraded feature for the deadlock.
- **The cache identity is unchanged.** `_provider_identity` still reports `None`
  for this provider's dim; adopting the child's reported dim would fail
  `identity_matches` on every existing sidecar and re-embed every corpus.
- **A timeout raises** rather than returning empty vectors, so `embed_sections`
  records `embed_failed` and preserves the sidecar. Requests chunk at 256,
  because `embed_sections` submits every cache miss in one call.
- **A wedged child is killed.** That is the property a thread cannot offer, and
  the reason this is a fix rather than a relocation.
- The child claims a private stdout for its protocol, inherits stderr, and exits
  when the server does. It opens no network connection and registers nothing —
  disclosed in the README's new "Background behavior, fully disclosed" section.

⚠ **The wedge itself still does not reproduce on the machine that reported it**,
so there is no A/B and this does not claim one. What is asserted instead is
stronger and deterministic: after a real embed, the server process's
`sys.modules` contains none of `sentence_transformers`, `transformers`, `torch`,
`scipy` or `sklearn`. The deadlock is unreachable rather than unobserved.

## [1.132.0] - 2026-08-12 - The loader deadlock has a stack, and the fix has a price tag

[#118](https://github.com/jgravelle/jdocmunch-mcp/issues/118) named at last, with
a native stack instead of a hypothesis. `py-spy dump --native` on a wedged
server, twice 25 s apart, identical:

```
ZwWaitForAlertByThreadId (ntdll)
RtlSleepConditionVariableCS
RtlEnterCriticalSection
<libopenblas64_...>            <- DllMain
LdrLoadDll / LoadLibraryExW (KERNELBASE)
```

The Windows **loader lock**, inside OpenBLAS's `DllMain`, reached through
numpy's `_multiarray_umath`. Not the GIL, not CPython's import lock — both
candidates in the report are ruled out, and "both threads idle" is explained: a
thread parked in `ZwWaitForAlertByThreadId` samples as idle. The Python-visible
half is a second thread stuck in `threading.Thread.start()` from
`subprocess.communicate` in `local_git_head`, because a new thread needs that
same loader lock to run its `DLL_THREAD_ATTACH` callbacks and so never sets
`_started`. Reproduced 7 runs in 8; an idle server never wedges, because with
nothing else running there is no second party to deadlock against.

⚠ **NOT the OpenBLAS thread pool**, which was the first explanation offered.
`OPENBLAS_NUM_THREADS=1` was measured against that reproduction and it **still
wedged**; at one thread the pool is never spawned.

**What ships, and what each piece actually covers:**

| | covers | default |
|---|---|---|
| subprocess import probe | an import that RAISES | on |
| `JDOCMUNCH_PRELOAD` (numpy) | paths reaching numpy without sentence-transformers | on, Windows |
| `JDOCMUNCH_PRELOAD_EMBEDDINGS` | the wedge itself, whole chain | **off** |

⚠⚠ **A subprocess probe cannot fix a deadlock, and shipping it as though it
could was the mistake this release corrects.** It answers "would this import
raise?" — a probe subprocess is single-threaded, so on a healthy install it
returns True and `warmup` then runs `embed_query`, which imports
sentence-transformers **on the warmup thread** beside the live server. That is
the wedge condition exactly. It rescued the machine it was written on only
because sentence-transformers genuinely raises there. Kept anyway: a provider
whose import raises is unusable, and learning that up front beats learning it at
the end of a heavyweight import chain.

⚠ Preloading numpy alone is also insufficient — the chain loads scipy, sklearn
and torch, and the issue's FIRST dump is wedged in
`scipy/sparse/linalg/_svdp.py`, a different DLL from the numpy one in the
second.

⚠⚠ **Why the real remedy is OFF by default: it collides with
[#110](https://github.com/jgravelle/jdocmunch-mcp/issues/110) and the collision
is structural.** The import is either on the main thread (slow handshake) or on
a background thread (possible indefinite hang); there is no third option in one
process. Windows nearly took the cost by default on the strength of two
handshake readings, 6.5 s and 11.4 s against a ~1.0 s baseline — then a **cold**
run of the same import took **73.77 s**, against 5.71 / 5.51 / 5.53 s warm.
torch is gigabytes of DLLs and the first import after a boot pays for all of
them, so the slow end of a 13x spread lands on the first server start after a
reboot: past a 30 s connect timeout, i.e. #110's outage verbatim. That trades a
probabilistic hang for a fairly reliable cold-start failure, so the switch goes
to whoever knows which one they have. **Wedged users set
`JDOCMUNCH_PRELOAD_EMBEDDINGS=1`.** Measured end to end: default handshake
1.13 s, opt-in 6.91 s.

⚠ torch/scipy/sklearn are **not** new cost — declared dependencies of
sentence-transformers that `warmup` has always loaded (verified: all five of
numpy/scipy/sklearn/transformers/torch reach `sys.modules` even on the failing
import). Nothing here adds work; it only moves where the work happens.

⚠⚠ **VERIFICATION STATUS, stated because this issue has already produced two
retractions: the mechanism is measured, the remedy is not.** There is no A/B.
The wedge stopped reproducing after ~30 server starts in **both** arms — the
same cold/warm effect the 73.77 s reading later made concrete. A first attempt
at an A/B was invalidated outright when a concurrent editing session changed
`provider.py` mid-experiment, so every later trial in both arms was already
running the other fix. Do not read a green run as proof.

Also fixed: four warmup tests that shelled out to the real sentence-transformers
and so asserted a property of the developer's site-packages. `#110`'s handshake
guard is intact and unchanged by default, with a note on why #118 must not
quietly relax it, plus a separate banner-asserting test for the opt-in path — a
ceiling in seconds is the runner-speed assertion #114 warned about.

Suite **2495 passed / 6 skipped**; `ruff check src/` clean.

## [1.131.1] - 2026-08-11 - A lexical corpus stops paying for numpy

Follow-up to 1.131.0, found by running it.

`_semantic_edges_matrix` imported numpy as its **first statement**, then returned
`{}` a few lines later whenever no section carried an embedding. For a corpus
indexed with `use_embeddings=False` that import is pure cost inside a function
guaranteed to produce an empty map.

⚠ **1.131.0 turned it into a PER-REFRESH cost.** Putting the sidecar rebuild on
the incremental path (#117) was right, but it also put this import on the path a
watch/refresh loop takes every single time. Previously only a full re-index paid
it. Fixing #117 without this is trading unbounded sidecar staleness for a
recurring import.

The early-out now runs first; numpy is imported only when there is a matrix to
build. Output is unchanged, and the reorder's safety is asserted rather than
argued: with no vectors the function returns `{}`, and `build` maps an absent id
to `[]` — exactly what the numpy-missing `None` fallback produces for the same
corpus. Both paths are pinned in the new tests.

⚠ **This is a real cost fix, but on the machine where it was found it is a
WORKAROUND for something else.** There, `import numpy` inside the running server
does not merely run slowly — it wedges: the same C-extension frame
(`numpy/core/overrides.py:8`) across dumps 30 and 50 minutes apart, while the
identical import takes 0.10 s standalone, 0.10 s on a worker thread, and 0.10 s
with the #110 fd swap replayed. That is
[#118](https://github.com/jgravelle/jdocmunch-mcp/issues/118), it is not
explained, and this release does not fix it — it only stops the lexical path
from reaching the import.

Tests `tests/test_jdoc_119_no_numpy_when_lexical.py` (6; **4 fail pre-fix**, 2
controls pass both sides). Suite **2439 passed / 6 skipped**; CI-equivalent
**2436 / 9**; `ruff check src/` clean.

## [1.131.0] - 2026-08-11 - The derived sidecars refresh on every path, and say when they don't

Found in-house on a 253-file corpus whose `.related.json`, `.terms.json`,
`.boilerplate.json` and `.duplicates.json` were three days older than the index
beside them, despite many refreshes in between.

### An incremental refresh never rebuilt them ([#117](https://github.com/jgravelle/jdocmunch-mcp/issues/117))

All four sidecar writes lived after `save_index` on the **full-index** path. The
incremental path returns before reaching them, so any index kept alive by
incremental refreshes served sidecars from whenever the last *full* index ran.
`get_related_sections` reads that file through `related_persist.lookup`, so its
answers described an arbitrarily old corpus. Staleness was unbounded, and
silent: the path never attempted the write, so there was no failure to see.

⚠⚠ **The naive fix is a silent WIPE, and it is worse than the staleness.**
Persisted section dicts carry no body text — `Section.to_dict` drops `content`
to keep the monolith small, and search re-reads it by byte range at query time.
Rebuilding the sidecars from those dicts would hand all four builders empty
strings: the glossary empties, boilerplate finds nothing, dedup finds nothing,
and every one of them reports success. Sections are therefore **hydrated**
before the rebuild — through the store's byte-range loader for untouched
documents, shadowed by this run's in-memory text for the files it just changed,
whose new bytes are not yet on disk under the old offsets.

⚠ The regression test for this is not the mtime check, which an empty rebuild
would also pass. It asserts that a term belonging to an **untouched** document
survives an incremental refresh, which is only possible if the body was re-read.

### A failed sidecar looked exactly like a clean one

Three of the four were wrapped in a bare `except Exception: pass`. #103 already
made this argument for the near-duplicate sidecar — "a silent skip is
indistinguishable from *no duplicates found*" — and it was never generalised.
All four now report through a new `sidecars_skipped` block on both paths, naming
the sidecar and the reason.

⚠ `dedup_skipped` is **retained** alongside it rather than folded in: it already
ships, and 1.x forbids removing a response key.

Both sidecar writes now go through one `_write_sidecars` helper, so the two
paths cannot drift apart again. Tests `tests/test_jdoc_117_sidecar_refresh.py`
(10). ⚠ The file cannot import pre-fix, so non-vacuity was proven with a
behaviour-only subset: **2 fail / 2 pass** across the fix. Suite **2433 passed /
6 skipped**; CI-equivalent (`uv run --python 3.13`) **2430 / 9**.

⚠ Fixtures are sized at 12 documents on purpose. Under ~5 the incremental path
re-materializes everything and the defect hides — the jdoc#107 lesson.

### Not fixed here, and not this repo's bug

#117 was filed claiming `index_local` takes 40–70 minutes on that corpus. It
does not: measured in-process it is **3 seconds**, on the same corpus, arguments
and index. The stall is real but lives in the MCP transport path between client
and server, not in this tool. Recorded on the issue rather than left implied.

## [1.130.0] - 2026-08-10 - A corpus exclusion survives every re-entry point

Two independently reported defects with one shape: a narrower corpus established
at index time was silently widened by a later entry point that said nothing
about corpus shape.

### The CLI destroyed a stored exclusion it could not express ([#116](https://github.com/jgravelle/jdocmunch-mcp/issues/116))

Reported by @pnm-jgb. The MCP `index_local` tool accepts `extra_ignore_patterns`;
the `index-local` CLI did not. Passing no patterns computed a `full` corpus
selection that **overwrote** the stored `full+shape:<hash>`, re-admitting every
deliberately excluded file. Third and last member of the
[#108](https://github.com/jgravelle/jdocmunch-mcp/issues/108) set, and worse than
the two fixed there: the CLI did not merely fail to *express* the setting, it
*destroyed* one already persisted.

⚠⚠ **The reported remedy would have been worse on its own.** "Preserve the
stored selection" was the right target, but only the **digest** was persisted,
never the patterns: `corpus_selection` records *that* a corpus was shaped and
never *how*. An inherited descriptor would therefore assert an exclusion the walk
could not reapply, giving an index that claims `full+shape:...` while containing
the excluded file. The pre-fix behaviour at least **disclosed** the widening.
Persisting the patterns is what makes inheritance honest.

Three parts:

1. **`corpus_shape_patterns` is persisted** beside the descriptor, through all
   five persistence paths. Written only when non-empty, so unshaped and legacy
   indexes gain no key and legacy files stay byte-identical.
2. **`None` and `[]` now mean different things.** `None` ("the caller said
   nothing" — the CLI, a watch refresh, every silent re-entry point) inherits.
   `[]` ("explicitly none") widens with the `corpus_selection_changed`
   disclosure. Resolved *before* discovery, because inheritance has to change
   which files the walk visits, not merely which descriptor is stored.
3. **`--extra-ignore-pattern`** (repeatable) and **`--no-extra-ignore-patterns`**.
   The clear flag maps to `[]` rather than `None`, because mapping it to `None`
   would mean "inherit" and do the opposite of its name.

⚠⚠ **This reverses a deliberate earlier decision.** jdoc#82's
`test_changed_ignore_selection_reconciles_and_discloses` asserted that a silent
refresh widens *and* discloses — the behaviour #116 reports as the bug. jdoc#82's
stated rule is "stored coverage never shifts under an unchanged identity", and
inheritance satisfies it more strongly: neither side moves, so there is nothing
to disclose. The old test pinned one *instance* of the rule, not the rule. It has
been rewritten to assert the invariant, with the disclosure path moved onto the
explicit `[]` branch. **Disclosure is not a safeguard when the entry point cannot
avoid triggering it.**

⚠ Indexes created before this release carry `full+shape:<hash>` with no stored
patterns, so there is nothing to reapply and they still widen on the next
refresh — but they now **warn** that the shape is unrecoverable and name the
remedy. Re-run once with the patterns to make them durable.

⚠ `_index_to_dict` is an explicit **allow-list**, not `asdict()`. The new field
round-tripped as empty through the dataclass, `save_index`, `update_index` and
`load` until it was named there. Any future field-adder hits this.

### The watcher re-admitted what discovery excluded ([#115](https://github.com/jgravelle/jdocmunch-mcp/issues/115))

Reported by @MotoMato85 with a complete two-session reproduction and acceptance
criteria adopted verbatim. After a full index excluded a file via the source
root's `.gitignore`, editing that file made `watch` add it, and its sections
became retrieval candidates.

⚠⚠ **The fix is in `watch.py`, not in `index_local`'s `paths=` branch, and the
reporter said so first.** A caller naming a file explicitly and bypassing
`.gitignore` is intentional and documented (SPEC.md, the 1.61.0 changelog): a
human asking for a specific generated file should get it. The watcher is not that
caller — it manufactures its path list from filesystem events, so the bypass
fires for files nobody asked for. jCodeMunch splits the same way for
`CACHEDIR.TAG`: explicit paths opt past the rules, the watcher fast path applies
them. A test guards that contract and passes on both sides of this change.

⚠ **The two fixes interlock**, and neither issue could have seen it because
neither fix existed yet. Once #116 made exclusion patterns durable, a watcher
ignoring them would reinstate pattern-excluded files. The filter applies both the
source root's `.gitignore` and the stored `corpus_shape_patterns`.

Filtering happens before `index_local` is called, so a batch of only-ignored
edits cannot log "re-indexed 1 file(s)" for work that did not happen.

### Tests

`tests/test_jdoc_116_corpus_shape_inheritance.py` (10; 7 fail pre-fix) and
`tests/test_jdoc_115_watch_respects_gitignore.py` (6; 4 fail pre-fix). Suite
2423 passed, 6 skipped, 0 failed.

## [1.129.0] - 2026-08-09 - JSON-RPC owns a private stdout, so provider init leaves the startup path

Closes [#110](https://github.com/jgravelle/jdocmunch-mcp/issues/110), reported
by [@pnm-jgb](https://github.com/pnm-jgb). 1.128.0 fixed only the outage half;
this is the rest, and it removes the reason the limitation existed.

### The real constraint

Warmup was never an optimization. It existed so a model load finished *before*
`stdio_server` owned stdout, because any other write to that stream breaks a
framed response. That is what pinned provider init to the startup path and cost
~7.6 s on every launch.

⚠⚠ `contextlib.redirect_stdout` could not lift the constraint: it rebinds
`sys.stdout` and nothing more. It cannot catch a C extension calling
`write(1, ...)` (tqdm, tokenizers, torch), a subprocess that inherited fd 1, or
another thread — and those are exactly the writers a model download produces.

### The fix

`stdio_guard.claim_stdout()` duplicates the real stdout, points file descriptor
1 at stderr, and hands the duplicate to the transport, which already accepts an
explicit `stdout`. Afterwards fd 1 **is** stderr for the whole process — Python,
native code and child processes alike — and the JSON-RPC stream is reachable
only through the handle the transport holds. The guarantee is structural rather
than a rule somebody has to remember at each new call site.

Warmup then moves to a background daemon thread. It still declines an uncached
model: downloading hundreds of megabytes unasked at every start, for a feature
the session may never use, is not something to do in the background either.

**Measured, same tree, provider vs `none`:**

| | `none` | `sentence-transformers` | provider cost |
|---|---:|---:|---:|
| v1.128.0 | 6062 ms | 13109 ms | **+7047 ms** |
| v1.129.0 | 4339 ms | 4245 ms | **-94 ms** |

The +7.0 s matches the reporter's independently measured ~7.6 s. (Baselines
differ between trees from cold-cache variance; the comparison that counts is
provider-vs-`none` within each tree.)

⚠ `_get_provider` is now lock-guarded. Construction became reachable from two
threads at once — the warmup and a tool call arriving before it finishes — and
without the lock both would build a provider, meaning two simultaneous model
loads with one silently discarded.

⚠ The existing guards stay. The jdoc#19 warmup ordering and the jdoc#65 CLI
`redirect_stdout` wrappers are now belt-and-braces; removing them in the same
pass is how a safety improvement becomes an incident.

⚠ Fails open. Under pythonw, or a harness that replaced `sys.stderr` with a
non-file object, the swap is skipped, the server starts as before, and it says
so on stderr. A server that starts with the old hazard beats one that will not
start.

### Verification

`tests/test_stdio_guard.py`, 10 tests, deliberately driven through real
subprocesses — an in-process test of a descriptor-level swap would be testing
the mock. Coverage includes the native `os.write(1, ...)` case, an inherited
child process, a background thread, unbuffered delivery, buffered-output
ordering, UTF-8, and both fail-open paths. The handshake test asserts the
*delta* between providers rather than an absolute time, since an absolute bound
would be a runner-speed assertion — the mistake jdoc#114 was about.

## [1.128.0] - 2026-08-09 - Every open issue closed: private corpora, startup cost, CLI opt-outs

Closes [#108](https://github.com/jgravelle/jdocmunch-mcp/issues/108),
[#110](https://github.com/jgravelle/jdocmunch-mcp/issues/110),
[#112](https://github.com/jgravelle/jdocmunch-mcp/issues/112) and
[#114](https://github.com/jgravelle/jdocmunch-mcp/issues/114). #110 and #112
were reported by [@pnm-jgb](https://github.com/pnm-jgb).

### #112 — a local summarizer target

Every valid `JDOCMUNCH_SUMMARIZER_PROVIDER` was remote cloud, so a private
corpus could have AI summaries or privacy, never both. This is not cosmetic:
the summary is embedded alongside the section, and the content itself is capped,
so for a long-section corpus the summary is the only channel through which
anything past that cap reaches the vector — retrieval quality was gated behind
exporting the corpus to a third party.

`openai-compatible` now joins the summarizer providers, configured with
`JDOCMUNCH_SUMMARIZER_URL` + `_MODEL` (+ optional `_API_KEY`), mirroring the
embedding side. The client machinery already existed — `_make_openai_compat`
serves openai, minimax and glm — only a configurable endpoint was missing.

It is deliberately **not** in `_PAID_CLOUD_PROVIDERS`, matching the embedding
precedent: requiring an explicit URL *and* model is itself the opt-in, and it
cannot be reached by a stray ambient key. A configured local target now
**outranks every cloud key** in auto-detect — falling through to a billed remote
provider while a local model sits configured would be the wrong default. An
explicit `none`, or an explicitly named cloud provider, still wins.

⚠ Naming the provider bypasses the configured-check, so a half-configured setup
fails at construction with a message naming the missing variable, rather than
later as an opaque connection error mid-index. Indexing continues with heuristic
summaries.

### #108 — the CLI can decline

`index-local` gained `--no-ai-summaries` (same spelling as `watch`) and
`--embeddings auto|on|off`, with `--no-embeddings` as an alias. The MCP tool
could express both per call and the CLI could express neither, so the documented
route sent section text to whatever summarizer the environment exposed with
nothing in `--help` saying so. Purely additive; no default changed.

### #110 — an uncached model no longer blocks the handshake

`serve` initialized the sentence-transformers provider before answering
`initialize`: ~7.6 s on every start with a cached model, and with an **uncached**
one the download landed in the same window. A 440 MB model pushed past the
client's 30 s connect timeout, so the server never registered and the error said
only "connection timed out" — naming neither models nor downloads. Changing one
env var became a one-cycle outage.

Warmup is now skipped when the model is not already in the local HuggingFace
cache, so the load moves to first use where it can report a real error.
`JDOCMUNCH_EMBED_WARMUP=0` skips it entirely.

⚠⚠ **Not** done as background warming, which is what the report asked for.
Warmup exists so the model load completes *before* `stdio_server` owns stdout;
`contextlib.redirect_stdout` is process-global, so a load running concurrently
with JSON-RPC cannot be redirected and its progress chatter would corrupt
framing for every request. Skipping is safe, backgrounding is not, and the
failure mode of getting that wrong is worse than the bug. The cached ~7.6 s
therefore remains by default — the outage is fixed, the fixed cost is opt-out.

⚠ Two bugs in the cache probe, both caught before release: a bare model name is
not the cache key (`all-MiniLM-L6-v2` lives under
`models--sentence-transformers--all-MiniLM-L6-v2`, so checking the literal name
reported the *default* model uncached on every machine that has it), and
`os.altsep` is `/` on Windows, so every org-qualified hub id was being probed as
a filesystem path — uncached on Windows and nowhere else. The probe fails open.

### #114 — a test asserted against a budget it did not own

`test_internal_record_lock_coordination_keeps_bounded_wait` asserted the whole
`delete_index` round trip finished in under 1.0 s while the step it waits on is
permitted exactly 1.0 s — unsatisfiable at the boundary, not merely tight. It
went red at 1.588 s on a Windows runner during the 1.127.0 release. The budget is
now the named `RECORD_LOCK_WAIT_SECONDS`, imported by the tests instead of
restated, and the upper bound distinguishes bounded from unbounded while the
behavioural asserts carry the rest.

## [1.127.0] - 2026-08-09 - An embedding-model rotation no longer leaves the index unqueryable

Closes [#109](https://github.com/jgravelle/jdocmunch-mcp/issues/109) and
[#111](https://github.com/jgravelle/jdocmunch-mcp/issues/111), both reported by
[@pnm-jgb](https://github.com/pnm-jgb) with root-cause analysis read off the
source and, for #111, measurements over a real 1,992-section corpus.

### The defect

Change the embedding model, re-index a corpus whose files have not changed, and
the run reported `success: true` while leaving the old vectors on disk. Every
search afterwards failed:

```
matmul: Input operand 1 has a mismatch in its core dimension 0 (size 768 is different from 384)
```

The index was unqueryable, not merely stale, and the only documented recovery
was `delete-index` plus a full rebuild.

⚠ **The reported line was not the one that fired.** The report locates the bug
at the incremental path's `embed_sections` call, where `entries` ends up empty
and an `if entries:` guard skips the write. That mechanism is real, but with
zero changed files `index_local` returns from the **"No changes detected"**
branch further up and never calls `embed_sections` at all. Fixing only the
guard would have left the reported repro broken. Detection now sits before the
incremental branch, so both paths are covered.

Two further failure sites turned up while confirming it, neither of them filed:

- **A sidecar can hold two widths at once**, after a rotation that touched some
  files. The old single-matrix build called `np.asarray` on ragged rows, which
  raised before any query was scored.
- ⚠⚠ **Without numpy there was no error at all.** `cosine_similarity` zips the
  two vectors, so a 768-dim query against a 384-dim vector truncates to the
  shorter and returns `0.707` — an ordinary-looking similarity. The numpy path
  failed loudly; this one returned confident garbage and recorded nothing. That
  is the worse of the two, and it was invisible.

### The fix

**Indexing escalates.** `cache.identity()` reports the sidecar's stored
`{provider, model, dim}`, or `None` when there is no sidecar. `load()` returned
`{}` for both cases, which is precisely why nothing could act on a rotation —
no caller could tell a first index from a model change. When the stored
identity does not match the active one, the run re-embeds the whole corpus
rather than the changed subset.

**The escalation is disclosed**, as `embedding_rotation: {from, to, action}`. A
caller who asked for an incremental refresh and got a full corpus re-embed is
owed the reason.

⚠⚠ **A paid cloud provider is never auto-escalated.** `watch.py` calls
`index_local` from a long-running daemon on every file-change batch and prints
only `re-indexed N file(s)`, so an unattended service would re-send the entire
corpus to a billed third party with the disclosure reaching nobody. Identity
can also change with no user action at all — an `openai-compatible` endpoint
restarted on a different model reprobes a new dimension — so "they changed the
model, so they want this" does not hold. Same reasoning as jcodemunch's
`refresh` forcing summaries off: a scheduled job must not bill unasked.

On `openai` or `gemini` the run instead returns
`action: "rebuild_required"` with the old vectors left intact, and search
degrades and discloses rather than failing. `JDOCMUNCH_ALLOW_PAID_EMBEDDINGS=1`
— the consent signal that already existed for this exact hazard, rather than a
second knob — restores automatic escalation; `--rebuild` is the explicit
one-shot override. Local providers are never gated.

⚠ **A provider outage during a rotation must not destroy the vector store.**
Purging on an empty pass is right when the corpus produced no vectors and is
data loss when `embed_texts` merely threw: the sidecar would be emptied and the
*new* header written over it, so the next run saw a matching identity and never
re-embedded — permanent and silent, jdoc#107's exact shape. Found while
reviewing the paid-provider question; the purge is now conditional on the embed
pass having actually succeeded.

**Querying degrades instead of dying.** Embedding matrices are bucketed by
vector width, and a query is scored only against the bucket it fits. A width
mismatch now yields lexical results plus `_meta.embedding_stale`, naming both
dimensions and the command that fixes it. ⚠ Degrading quietly would have traded
a loud failure for a silent one, which is the same defect wearing a hat.

**`semantic_search` is reported on the no-change payload too.** It was present
on the full-rebuild path and absent on the incremental ones, so a caller could
not distinguish "embeddings are healthy" from "embeddings were never looked
at". Absence is not a status.

**`index-local --rebuild`** forces a full pass from the CLI, which previously
had no way to express it short of `delete-index`.

### #111 — the embed char cap is configurable, and part of the identity

`_section_embed_text` truncated section prose at a hardcoded 1000 characters.
Measured over 1,992 sections, that withheld **41.2%** of available prose
(778,236 → 457,284 tokens), and the median section already exceeded the cap.
Because 1000 characters is roughly 250 tokens — just under all-MiniLM-L6-v2's
256-token window — the cap, not the model, was the binding constraint: moving
to a longer-context embedding model recovered almost nothing, because the text
never reached its window.

**`JDOCMUNCH_EMBED_CHARS`**, default `1000`. The default is unchanged
deliberately: raising it would invalidate every existing index and shift recall
for users who never asked.

**The cap is part of the embedding identity**, not merely a cache-key salt. The
report proposed salting the per-section key and noted that adding the cap to
the header would be more robust — it is in fact the part that works. Salting
alone leaves the header matching, so the old entries still load and merge with
the new ones and the sidecar accumulates *both* derivations. And on an
unchanged corpus, nothing reaches the embedder at all, which is #109 again one
layer down. Both are in: the cap salts the key *and* sits in the header, so a
cap change escalates and discloses exactly like a model rotation.

⚠⚠ **The migration rule is the risky part, and it bites twice.** Sidecars
written before this release have no `embed_chars` field and were all built at
1000, so absence means 1000, not "unknown". Reading absence as a mismatch would
have escalated *every existing index* to a full re-embed on its next run — a
corpus-wide bill for users who changed nothing.

The same trap sits in the key salt, and the report's patch sketch walks into
it: salting unconditionally makes the new `h#pv1-1000` miss against the `h#pv1`
already on disk, so every user on the default re-embeds their entire corpus on
upgrade to arrive at byte-identical vectors. **The default cap adds no salt.**
Four tests pin both halves in both directions, including an end-to-end upgrade
from a sidecar written exactly as 1.126.1 wrote it, asserting zero re-embeds.

### Verification

`tests/test_embedding_rotation.py`, 52 tests. Run against the unmodified
v1.126.1 tree in a throwaway worktree, 19 fail — including the reporter's exact
error string and payload shape. The three end-to-end indexing tests fail there
on behavior, not on a missing helper, which is the point of writing them that
way.

Still open from these two reports: nothing. #109's four suggestions and #111's
proposal are all in.

## [1.126.1] - 2026-08-09 - Dotted directories are skipped by rule, not by a list of twelve

Closes [#113](https://github.com/jgravelle/jdocmunch-mcp/issues/113). Found
in-house when an index of 243 notes reported 486 documents.

### The defect

`SKIP_PATTERNS` was a twelve-entry denylist, so the walk skipped exactly the
dotted directories somebody had thought of in advance and descended into every
other one. Any tool writing a dotfile cache into a corpus had that cache
ingested as documentation.

⚠ **This is not [#102](https://github.com/jgravelle/jdocmunch-mcp/issues/102).**
That was `lstrip("./")` eating the leading dot of a *gitignored* path. Here
nothing is gitignored and the fixtures are not git repos, so there was no
pattern to miss: the directories were never pruning candidates.

**What it cost.** A sibling tool wrote a projection into `.jmemorymunch/` inside
an indexed corpus. Every note was then indexed twice, and the second copy was
not a copy: a lossy condensation roughly a fifth the size, frozen at the moment
the projection was built. A section search could answer from the condensation
with nothing marking it as a summary or as stale. `.claude/` is the same hazard
in a code repo, where agent instructions come back as project documentation.

### The rule

`is_skipped_dot_dir()` in `tools/_constants.py`, called by both walkers.
Directories whose name begins with a dot are pruned, which inverts the failure
mode: the next tool to write a dotfile cache into an indexed tree needs no
change here.

- **`.github` is allowlisted.** It is dotted and legitimately holds
  `CONTRIBUTING.md`, issue templates and often a docs tree. Skipping it would
  trade one silent omission for another.
- **`include_dot_dirs` is the opt-back-in**, on `index_local` and on the MCP
  tool schema, taking directory names rather than paths.
- **Pruned directories are counted** as `dot_directory` in `skip_counts`. The
  silence was the reportable half: a walk that quietly drops a subtree looks
  exactly like a corpus that never had one.
- ⚠ **Both walkers, one rule.** `index_local` and `index_repo` each carried
  their own `_should_skip`; `index_repo` filters a flat GitHub tree with no
  `os.walk` to prune, so it checks every leading component instead.

⚠ **`SKIP_PATTERNS` keeps its dotted members deliberately.** Removing `.venv/`
and `.git/` looks redundant once the rule exists and is a regression: the list
is matched as a path substring by callers this change does not touch.

### Three cases pinned by test, because reasoning gets them wrong

- **A corpus whose root is itself dotted** is unaffected. Matching on the
  absolute path, or on the root's own name, empties such a corpus and reports
  success.
- **A dotted directory named in `paths` is still indexed.** Naming it is a
  request, not a stray cache; only dotted directories below it prune.
- **`.gitignore` is kept.** A dotfile file is not a directory.

New `tests/test_dot_directory_pruning.py` (30). The file cannot import against
pre-fix HEAD, so non-vacuity was proven with a behaviour-only subset there:
**6 fail, 2 pass**, and both passing cases are the controls. Suite
**2295 passed / 6 skipped**, `ruff check src/` clean. No INDEX_VERSION or
tool-count change; `include_dot_dirs` is an additive optional argument.

## [1.126.0] - 2026-08-08 - Retrieval confidence is scored on the right scale

Follow-up to [#106](https://github.com/jgravelle/jdocmunch-mcp/issues/106). We
told the reporter the weight tuner exists precisely to move the ranking weight
off its default. Checking whether that was true found something worse than the
slowness we had already disclosed.

### The confidence signal was scale-corrupted

The `strength` sub-signal of retrieval confidence reads a raw top-1 score
through a curve that was hardcoded to the BM25 scale. BM25 tops out in the
tens. A fused reciprocal-rank score tops out at `1/(k+1)`, about 0.0164. A
cosine tops out at 1.0. All three were scored on the same curve.

Measured on identical relative separation between the top two results:

| scorer | top-1 | confidence |
|---|---|---|
| BM25 | 20.0 | 0.6205 |
| fused | 0.0146 | 0.0872 |

Same ranking quality, seven times the confidence, entirely from the units.

Two consumers read that number, so the damage was not cosmetic:

- The `low_confidence` verdict refuses to mint a citable absence claim.
  Searches using the semantic channel were being disqualified from evidence
  they had earned.
- The weight tuner compares mean confidence with and without the semantic
  channel. The scale gap swamped the real signal: it read `semantic_hurts`
  with a delta of −0.53 and stepped the weight down every round, to the 0.10
  floor, on data where the semantic channel was answering the queries. Not
  slow to reach a better weight — actively walking away from one. Measured
  over seven consecutive rounds before the fix, one round after.

Each scorer now declares the score at which `strength` saturates. The BM25
curve is unchanged: `1 - exp(-3t/12)` is algebraically identical to the old
`1 - exp(-t/4)`, so lexical confidences are byte-identical to 1.125.0 and only
the modes that were wrong move. An unknown mode falls back to the BM25 ceiling,
so a caller that does not pass one is unchanged rather than newly wrong.

**This changes `_meta.confidence` values upward for searches that use the
semantic channel, and with them some `low_confidence` verdicts.** If you gate
CI on a confidence threshold, re-check it.

### The tuner takes a step proportional to the evidence

A flat ±0.05 meant crossing the useful range took nine successful rounds of 50
or more qualifying events each. The step now scales with the measured gap, from
0.05 at the decision threshold up to a bounded 0.20 when the evidence is
decisive. It stays bounded on purpose: the sign is what the ledger tells us,
and the magnitude of a confidence delta is not a calibrated distance to the
right answer.

### A single-mode workload can now set the weight instead of waiting

The tuner learns by comparing modes. A user who always runs one mode produces
no signal at all, however long they run, and the old response said only
`no_signal_split`. It now explains that the workload is single-mode, that
waiting will not help, and what to do instead.

New `tune_weights(repo=..., set_weight=...)` persists a measured value
directly. It deliberately does not require telemetry — that gate exists because
there is nothing to learn from without a ledger, and writing down a value you
have already measured needs no ledger. Out-of-range values are clamped and the
response reports it.

Tests: `test_tuner_reachability.py` (20, 18 fail before the fix). Suite 2265
passed / 6 skipped. No index version change.

## [1.125.0] - 2026-08-08 - A partial embed pass no longer discards saved vectors

Two reports from @faxik ([#106](https://github.com/jgravelle/jdocmunch-mcp/issues/106),
[#107](https://github.com/jgravelle/jdocmunch-mcp/issues/107)), both measured on
a 5,300-section corpus.

### #107 — incremental indexing dropped vectors for untouched documents

`embed_sections` finished by calling `cache.write`, which is documented as an
atomic rewrite of the whole sidecar. That is correct on a full index, where the
sections it was handed are the entire corpus. On an incremental refresh it was
handed only the changed documents, and every vector belonging to an untouched
document was discarded.

Observed three times on the same corpus: **5,316 vectors → 21**, then 224, then
48. Each run exited 0 with no warning.

Since v1.75 the sidecar is not a cache. Vectors are stripped from the index
monolith at save time and read back from `<name>.embeddings.jsonl`, so losing
an entry loses the vector. Queries kept returning results; the semantic channel
ranked almost nothing.

It does not reproduce on a small corpus — under about five documents the
incremental path re-materializes everything anyway, so the rewrite happens to
contain the corpus.

- `embed_sections` now merges into what is already on disk. New `prune=True`
  argument requests the old rewrite and is passed only from the two
  full-corpus call sites, where stale vectors for removed sections should go.
- Merging is the default, so a caller that does not opt in cannot lose data.
- Provider or model rotation still purges: the identity check already returns
  an empty set on a mismatch, so the merge has nothing to carry forward.
- Two further call sites were passing no index identity at all, which disabled
  the cache outright: `index_file` (the auto-reindex hook path, whose vectors
  were therefore never persisted) and `index_repo` (which re-embedded from
  scratch on every refresh). Both now use it.
- New `cache.append_entries` lets the save-time safety net extend an existing
  sidecar. It never rewrites rows and never replaces an existing identity
  header.

### #107 — indexing now reports embedding coverage

The write bug was invisible from outside: exit 0, no warning. The reporter
ended up instrumenting it themselves, comparing sidecar rows against
`section_count` after every reindex.

`index_local`, `index_repo` and `index_file` now return `embedded_sections` and
`embedding_coverage`, and emit a warning below 50%. Both keys are omitted when
the index has no sidecar, so a lexical-only index does not report `0.0`.
Coverage is counted from sidecar keys, never its vectors.

### #106 — the effective ranking weight now says where it came from

With the stock `semantic_weight` of 0.5, none of 15 paraphrased queries were
answered in the top 5 — worse than turning the semantic channel off entirely —
while ranking the same stored vectors by cosine alone answered 5. Keyword
recall was flat at 93.3% from 0.0 all the way through 0.95.

Reciprocal rank fusion at `k=60` structurally penalises a result that is strong
in one channel and absent from the other, which is the shape of a paraphrase
answer. Nothing in the response indicated a weight was involved, so the failure
read as broken vectors.

- `_meta.semantic_weight_source` reports `caller`, `tuning.jsonc` or `default`.
  The weight's value was already reported; its origin was not.
- `_meta.semantic_weight_clamped_to` appears when a hand-written override was
  out of bounds, instead of clamping silently.
- The tuner's ceiling moves from 0.85 to 0.95. It was below the measured
  optimum, and it was enforced inconsistently: a value in `tuning.jsonc` was
  clamped, an explicit call argument was not. 1.0 is the value worth excluding
  — keyword recall dropped only there.
- Omitting the argument is now the only way to request the tuned weight.
  Passing 0.5 explicitly used to be indistinguishable from omitting it and was
  silently overridden. The tool schema no longer declares a default, so a
  client that fills defaults in cannot mute the tuner.
- A `repo_group` search reports the weight and its source per member, since
  each member resolves its own.

Not changed, deliberately: the 0.5 default itself and the `k=60` fusion
constant. One corpus is not enough to move either, which the reporter said
first.

Tests: `test_embedding_sidecar_preservation.py` (18), 
`test_semantic_weight_provenance.py` (22). Suite 2245 passed / 6 skipped. No
INDEX_VERSION or tool-count change.

## [1.124.3] - 2026-08-07 - A lint gate, and the NameError it found

CI had no lint job. It has one now, and adding it immediately surfaced a latent
defect shipped in v1.124.0.

### The defect

```
src/jdocmunch_mcp/server.py:2003  F821 Undefined name `logger`
```

`_declared_properties` logged through a module-level `logger` that this file has
**never defined**. The call sits inside `except Exception:` -- the handler whose
job is to swallow a failure -- so any real failure of `_all_tools()` raised
`NameError` **out of** the handler and turned a handled error into a crash.

`logging` was not imported at module scope either; the one other logging call in
this file imports it locally inside its function. Both fixed, with four
regression tests that force the error path and assert it survives.

The other two F821s were `OrderedDict` inside **string annotations**, which are
never evaluated at runtime and had a real local import. Not bugs, but
unresolvable for `typing.get_type_hints`, so they now import under
`TYPE_CHECKING`.

### The gate

`ruff check src/` runs once on Linux, outside the test matrix.

⚠ **`select` is explicit**: `["E4", "E7", "E9", "F"]`. Ruff's DEFAULT rule set is
not stable across versions, and this repo has no `uv.lock` to pin ruff with.
Measured in a clean environment: an `ignore`-only config under ruff 0.16.2
resolved **446 findings** where the intended set gives a handful. Widening the
set is now a decision someone makes rather than something a ruff upgrade does.

⚠ `ruff` is in the dev group, because `uv run ruff` fetching it on demand locally
is precisely what hides its absence from CI.

Fixed to make the gate green: 14 unused imports (each verified to have no
importers elsewhere, since an unused import can still be a re-export).
Grandfathered with counts and reasons: `E402` (65 deliberate lazy imports) and
`F841` (2 dead locals).

⚠ Not copied from jcodemunch-mcp: its lint job runs `uv sync --locked`, which
would fail here because `uv.lock` is gitignored. This job uses plain
`uv sync --group dev`, matching this repo's own test job.

### The lesson is not "add a linter"

jcodemunch-mcp HAD this check. It failed on four consecutive releases and nobody
read it. A gate is worth exactly as much as the habit of reading it, which is why
the release checklist now names both the lint step and reading the CI run.

## [1.124.2] - 2026-08-07 - Text-mode IO and CLI output declare their encoding

Suite parity with jcodemunch-mcp, which swept three directions of the same cp1252
hazard. This repo was scanned separately; nothing about a defect living in one
server implies it lives in its siblings, and nothing implies it does not.

| Direction | Found here |
|-----------|------------|
| subprocess **input** | 0, already clean since the 2026-08-03 sweep |
| our own **output** | 7 lines in `cli/init.py` |
| **file IO** | 4 sites |

### File IO

`open()`, `Path.read_text()` and `Path.write_text()` use the platform default
when no encoding is given, which is cp1252 on Windows. Reading a UTF-8 file then
raises on the five bytes cp1252 leaves undefined (`81 8D 8F 90 9D`) and silently
mangles everything else. Fixed at the savings tracker (3) and the WSL `/proc/version` probe.

⚠ Every one of these holds ASCII-only content today (JSON with ASCII keys, and `/proc/version`), so nothing
was corrupt. The exposure is a future non-ASCII value landing in one of them.
Stated plainly rather than dressed up as a bug fix.

### Output

`cli/init.py` prints `—` and `•`. Both **are** cp1252-encodable, so nothing
crashed -- piped output simply went out as cp1252 bytes and a UTF-8 consumer got
mojibake, with nothing raised on our side. jcm had a character cp1252 cannot
encode at all and died outright. Same defect, different symptom, and the quiet
one is harder to notice.

`_force_utf8_stdio()` now runs at the top of `main()`, before any subcommand can
write, so the next character added does not decide which symptom this repo gets.
`PYTHONIOENCODING` is honoured as an opt-out, `errors="replace"` guards against
surrogates from path decoding, and the MCP stdio transport is unaffected because
it wraps `sys.stdout.buffer` -- asserted by a test, not remembered.

### Guards

Two AST guards ported from jcodemunch-mcp, each with an **empty ratchet**: a new
unencoded call fails, and a listed exemption that gets fixed must be deleted so
the set cannot decay into a permanent excuse.

The file-IO scanner matches the file mode **by value** rather than by argument
position, because `open(file, mode)`, `path.open(mode)` and `wave.open(file,
mode)` put it in three different slots -- and two earlier position-based versions
each produced a different class of false positive. It is tested in both
directions: correct code must not be flagged, broken code must be. A guard with
false positives is one nobody believes, and a ratchet nobody believes collects
exemptions.

⚠ The non-vacuity floor is sized to THIS repo's tree (100+ files), not copied
from jcm. A floor larger than the tree fails forever; a floor of 1 passes over a
scan that collapsed to nothing.

### A finding that turned out not to be one

While bumping version pins I noticed `uv.lock` recording an older version than
`pyproject.toml`, and started writing it up as drift that jcodemunch-mcp's
`test_lockfile_version_sync.py` gate would have caught.

It is not drift. **`uv.lock` is gitignored in this repo, deliberately** -- CI runs
plain `uv sync`, not `uv sync --locked`, so a committed lock would silently change
dependency resolution. The file is a local artifact and cannot drift across
releases because it was never in a release.

Recorded here because the near-miss is the useful part: porting jcm's lockfile
gate would have shipped a test that fails on a fresh clone, where no `uv.lock`
exists. jcm tracks its lock and this repo does not, and that asymmetry is a
decision, not an oversight. Suite parity is for behaviour contracts, not for
whatever the other repo happens to have in `tests/`.

## [1.124.1] - 2026-08-07 - an ignored argument must not be able to back an absence claim

Completes #104. v1.124.0 disclosed ignored arguments and stopped there. That is
the smaller half.

jDocMunch mints citable `absent:<sha>` references (v1.117.0). A call whose
scoping argument was silently dropped could still reach `state: "absent"` and be
cited as proof the target is not there -- and the whole point of #104 is that
such a call returns a WIDER result than requested, so "not found" is exactly the
claim it is least entitled to make. The call that ran is not the call that was
requested; it cannot prove anything about what was asked for.

**This contract already existed in the other two servers.** jcodemunch shipped
it in v1.108.175 after finding the defect live (a `search_text` call passing
`regex=true` when the parameter is `is_regex`), and jdatamunch carries the port.
jDocMunch was the one server without it, which is why #104 was reportable here
and not there. The v1.124.0 fix was written from the report rather than from the
sibling implementations, so it reproduced the disclosure and missed the refusal.

`tools/_arg_contract.py` is now present in all three, with the shared note text:

> The call that ran is not the call that was requested, so this result cannot be
> read as evidence the target is absent.

- `degrade_absent_verdict` downgrades `absent` to `degraded` and records why.
  It runs BEFORE the absence-evidence block reads the verdict, so `note_absence`
  refuses to mint rather than minting and retracting. Ordering is the fix; a
  test asserts the call order in the dispatcher source.
- Only the absence CLAIM is refused. `ok`, `degraded` and `low_confidence` are
  untouched, so a caller does not lose a usable result over a typo'd flag.
- Disclosure is now also TOP-LEVEL (`ignored_arguments` +
  `ignored_arguments_note`), matching jdatamunch, which documented that shape
  for the same reason it applies here: this server strips `_meta` by default.
  `_meta.ignored_arguments` is retained because v1.124.0 shipped it and the 1.x
  contract forbids removing a response key -- it is also what jcodemunch emits,
  so a cross-server consumer reading either spelling works.

Tests: `tests/test_unknown_arguments.py` grows to 23.

## [1.124.0] - 2026-08-07 - four reported defects: ignored dot-directories, an unbounded sidecar, silent argument drops, and a verification that verified the wrong bytes

Closes #102, #103, #104, #105.

### #102 - gitignored dot-directories were walked and indexed (@faxik)

`str.lstrip` takes a character SET, not a prefix, so
`f"{dir_rel}/{d}/".lstrip("./")` ate the leading dot of the first path
component:

```
"./.worktrees/".lstrip("./")   ->  "worktrees/"    # pattern no longer matches
```

`.venv/`, `.tox/`, `.next/`, `.cache/` and `.worktrees/` were therefore walked
despite `.gitignore` listing them and `git check-ignore` agreeing. Undotted
directories were pruned correctly, which is exactly why this read as working.
The per-file fallback at the same site was corrupted the same way, so files
nested under a leaked directory did not get caught there either.

Reported impact: 9,813 documents indexed where ~3,100 exist, roughly 48 copies
of one corpus, because git worktrees lived under a gitignored `.worktrees/`.
Duplicates are not only a cost - near-identical sections from stale branches
compete with the live one, so retrieval quality degrades too.

Both sites now use a shared `_walk_rel` helper with prefix semantics.

The idiom was swept across the suite before fixing: 14 occurrences in
jcodemunch, 5 here. **jcodemunch's indexer does not share this defect** - it
prunes on the bare directory name (`skip_dirs_regex.match(dir)`) rather than a
constructed relative path. Its remaining occurrences are path normalizers, a
separate and lower-severity class, deliberately not folded into this release.

### #103 - the near-duplicate sidecar was unbounded and its skips were silent (@faxik)

`retrieval/dedup.py::detect_clusters` is all-pairs Jaccard with a length
pre-filter. The pre-filter prunes to ~30% of the space, which is a constant and
not a change of asymptote. Measured wall clock grows ~O(n^2.3):

| Sections | Wall clock |
|---------:|-----------:|
|    5,931 |      7.4 s |
|   12,493 |     42.2 s |
|   25,329 |    206.7 s |

The code comment already said "fine up to a few thousand sections" and was
right. Nothing enforced or surfaced that ceiling: the sidecar ran on every
index with no flag and no size guard, and the caller's bare
`except Exception: pass` meant a skip would have been silent too.

**The silence was the defect; the runtime was its symptom.** A skipped sidecar
was indistinguishable from one that found no duplicates.

Now: a section ceiling (default 20,000, `JDOCMUNCH_DEDUP_MAX_SECTIONS`, `0`
disables, an invalid value falls back to the default so a typo cannot uncap an
O(n^2.3) loop), an `enabled` opt-out, and a `dedup_skipped` block in the
`index_local` response naming the count, the ceiling and the knob that moves it.
The default sits above every published benchmark corpus (largest 10.4k), so the
guard fires where the curve has turned over rather than where it is merely
non-linear.

MinHash + LSH banding is the real fix and is deliberately NOT in this release.

### #104 - unknown tool arguments were silently ignored (@faxik)

`get_toc{doc_path: "CLAUDE.md"}` returned the entire corpus TOC. `doc_path` is
`get_document_outline`'s parameter; `get_toc` scopes with `path_glob`.

The direction is what makes it worth fixing: an agent that means to SCOPE a call
and misnames the parameter silently gets a much LARGER response than it asked
for, which is the failure this server exists to prevent.

Rejecting unknown properties would be the stricter answer and is not available
here - the 1.x contract does not permit a previously-accepted call to start
raising. So the response now carries `_meta.ignored_arguments`, additive and
omitted when empty.

Two details that decide whether it works at all: the property sets are built
from the UNFILTERED catalog, since a tool hidden by a tier filter or
`JDOCMUNCH_DISABLED_TOOLS` still has a schema; and the block is attached AFTER
meta_fields filtering, because the default config strips `_meta` entirely and a
warning the default deletes is no warning at all.

`get_toc`'s description now points at `get_document_outline` for the
single-document case, per the reporter's docs-only suggestion.

### #105 - verify_index verified the cached mirror while its docs promised the live source (@T0R0-xp)

Confirmed. `verify_index` reads `store._content_dir()`, so both sides of the
comparison come from the index and a source file edited, truncated or deleted
after indexing still verifies clean. The reporter demonstrated this with a
same-length modification, which rules out a size check passing for the wrong
reason.

The module docstring said it "byte-range-reads its current on-disk content",
which reads as the workspace. **The description was wrong, not the behaviour.**
Cache verification is a real check - corruption of `~/.doc-index` is what B1/B2
of the v1.10 audit were about - and flipping the default would silently change
what existing CI gates on.

So the default is unchanged and now honest, and the other question is finally
askable:

- `source="cache"` (default): index integrity. `_meta.verifies` states in words
  that a clean result is NOT proof the source is current.
- `source="live"`: workspace integrity under the index's `source_root`. An
  edited source drifts, a deleted one goes missing.
- `_meta.verify_layer` names which one ran, on every call.

A live check with no recorded `source_root` reports `no_source_root` for every
section rather than falling back to the cache. Falling back would answer the
cache question under the live label, which is the confusion being fixed.

Same disclosure discipline as the v1.122.0 content tools, which hit this exact
cached-mirror-vs-live-source split and resolved it the same way.

**Open question for the maintainer**, recorded rather than decided: whether
`live` should become the default. v1.122.0 flipped the content tools to
live-when-available, which argues yes; it would change counts for anyone gating
CI on `drift_count == 0`, which argues for doing it deliberately.

### Tests

2,144 passed, 6 skipped, 0 failed. New `tests/test_gitignore_dot_directories.py`
(20; under the old semantics 10 fail and 10 pass, the latter being controls),
`tests/test_dedup_ceiling.py` (17), `tests/test_unknown_arguments.py` (15,
including a whole-catalog round-trip proving no tool flags its own declared
arguments), `tests/test_verify_index_source_layer.py` (19, built on the
reporter's four-file fixture).

No INDEX_VERSION change. All additions are additive per the 1.x contract.

## [1.123.2] - 2026-08-05 - a 5.9 MB marketing image was 87% of the source distribution

`tests/infographic.png` was a promotional graphic that had been sitting in the
test directory since the initial commit. Nothing referenced it: no test, no
module, no documentation, no workflow. At 5,895,033 bytes it accounted for
**87% of the 6,769,591-byte sdist** across only 607 entries, so every install
from source paid for it.

It was also stale collateral rather than evidence. The figures on it were
generated for an early v1.x and were never traceable to anything in
`benchmarks/`, which is where reproducible numbers for this project belong.
Removing it and keeping the measured results is the same correction 1.123.1
applied to TOKEN_SAVINGS.md.

Measured on the built artifacts: **6,769,591 bytes -> ~903 KB (-86.7%),
607 -> 606 entries.** (Approximate on the new side deliberately: stating the
exact byte count inside this file changes it.) The largest remaining entry is the whitepaper PDF at
193,417 bytes. No code change, no test change, no wire-format, tool-count or
INDEX_VERSION change; suite 2063 passed / 6 skipped.

## [1.123.1] - 2026-08-05 - README rewritten as a landing page; TOKEN_SAVINGS.md rebuilt from measured runs

- README restructured to identity -> value -> evidence -> install -> quickstart -> capabilities -> architecture -> security -> limitations -> licensing; 793 -> 226 lines. New Limitations section.
- TOKEN_SAVINGS.md: three of four tables were illustrative figures presented as measurements and are removed. Replaced with results traceable to benchmarks/ (Kubernetes, wiki, SciPy, LangChain) including the 5,987-31,757 per-query spread.
- TOKEN_SAVINGS.md cost model corrected: `claude_opus` was documented at $15.00/1M, the retired Opus 4.0/4.1 rate. The shipped code uses $5.00/1M, so the published avoided-cost figure overstated threefold. `claude_sonnet` and `claude_haiku` were undocumented; all four now match token_tracker.py.
- No code change. Docs only.

## [1.123.0] - 2026-08-04 - offloadable-work annotation, off by default

`get_section` and `get_sections` can now tell you whether the work their payload
enables is grunt-work a cheaper model can do. Set `JMUNCH_OFFLOADABLE=1` (or
`JDOCMUNCH_OFFLOADABLE=1` for this server alone) and each reply carries an
advisory `_meta.offloadable` block. Off by default.

**We label. We never route, execute, or hold model credentials.** No new
process, no network call, no new tool, no model of ours runs.

Routers classify the *prompt*, because that is all they can see. This sits
downstream of retrieval and classifies *the evidence just assembled*: whether
the section content is actually in the payload, how many documents it spans,
whether anything was truncated, and whether freshness came back unknown.

Tri-state and reason-coded, never a bare score, and it fails closed — every
unknown bearing on the answer disqualifies. `verify_with` names the call that
would adjudicate a cheaper model's answer over the payload.

⚠ **This is why v1.122.0 shipped first.** A section whose source cannot be
checked, or that comes back stale, is refused rather than labelled. Before the
identity tools disclosed freshness there was nothing to refuse on, and every
payload would have been rejected on `TRI_STATE_UNKNOWN`.

Identical field contract in jcodemunch-mcp (symbols/files) and jdatamunch-mcp
(columns/datasets): the vocabulary is *units* and *containers*, and a pinned
`CONTRACT_DIGEST` plus a generated contract test fails the build in any of the
three that drifts.

Additive: one new `_meta` key, emitted only when gated on. No tool, schema or
`INDEX_VERSION` change. Tests `tests/test_offload_contract.py` (23).

## [1.122.0] - 2026-08-04 - a content read discloses its freshness, and `fresh` means proven

`get_section` and `get_sections` returned bytes with no indication of whether
the file they came from had changed — or been deleted — since indexing.
`search_sections` has carried per-section freshness since v1.16.0; the tools
that hand a caller actual content carried none. A content read is a claim about
what a file holds right now, so both now emit `_meta.freshness`, `_meta.verdict`
and `_meta.drift_layer`.

⚠ **Two over-claims were fixed in the probe itself, and without them the new
disclosure would have been worse than none.**

`FreshnessProbe._classify` answered `fresh` when it had compared nothing: a
section carrying no `doc_path`, and a file that exists but whose bytes could not
be read (`_file_hash` returns `(None, True)` on `OSError`) both fell through
every comparison to a closing `return "fresh"`. Both now return `unknown` — a
comparison that could not be made is not the same fact as one that succeeded.

`summary()` compounded it by tallying three buckets and silently dropping
anything else, so such a section vanished from the aggregate entirely and the
counts could sum to fewer than the sections they described. It now counts
`unknown`, and an absent or unrecognised bucket counts as `unknown` rather than
disappearing.

⚠ **The default probe compares against jdoc's cached content mirror, which does
not change when the workspace file does.** Wired that way, the new reading
answered `fresh` for a file that had been edited AND for one that had been
deleted — a disclosure that discloses nothing. The content tools now use the
jdoc#71 live-source layer when the index records a usable `source_root`, and
report which layer answered in `_meta.drift_layer` rather than leaving it to be
assumed.

`build_verdict` gained the same tri-state treatment its siblings received: the
`"stale" if index_stale else "fresh"` expression is extracted as `index_channel`
and takes an optional richer reading. Callers passing only the Boolean keep
their previous behaviour exactly.

New `section_verdict_for_index` backs the identity tools. A batch verdict takes
the **worst** section reading, never the first or an average — otherwise one
stale section rides out under an `ok` covering the others, and the caller may
never see the per-section flag.

Additive: new `_meta` keys only, no tool, schema or INDEX_VERSION change. A
section whose freshness cannot be established now reads `unknown` where it read
`fresh`, which is the correction, and per-row `_freshness` is retained for it
because only `fresh` rows are dropped as noise.

Tests `tests/test_identity_freshness.py` (20), including a non-vacuity test
reproducing the old expression. Suite 2063 passed / 6 skipped.

## [1.121.1] - 2026-08-03 - git output is decoded as UTF-8, not as cp1252

In-house, found by an AST sweep across the suite after the same defect was
reproduced in jcodemunch-mcp. Reproduced here before it was fixed, and verified
at `index-local` rather than at the function that was edited.

### Fixed

- **`index-local` failed outright for any corpus checked out under a path with
  a non-ASCII character in it.** `subprocess.run(..., text=True)` with no
  `encoding=` decodes the child's output with `locale.getpreferredencoding()`,
  which on a stock Windows box is **cp1252**. Git emits UTF-8.

  ⚠ **The trigger is `git rev-parse --show-toplevel`, which prints the
  repository's absolute path raw and unquoted** — unlike `status` and
  `ls-files`, whose paths pass through `core.quotepath` and come back ASCII.
  `_git_root` is the gateway every git-aware path in the package goes through,
  so this was not local to one feature. On Windows the most common way to have
  a non-ASCII character in your checkout path is your own user name.

  Measured on the reproduction: a corpus at `...\Ýcorpus` (UTF-8 `c3 9d`; `9d`
  is undefined in cp1252) returned
  `{"success": false, "error": "Indexing failed: 'NoneType' object has no
  attribute 'strip'"}`. **Not a degraded index — no index at all.** After the
  fix the same corpus indexes with `head_sha` populated and
  `sha_certified: true`.

  ⚠ The error message named neither git nor encoding, because
  `UnicodeDecodeError` is raised inside `subprocess`'s **reader thread**: no
  `try/except` around the call can catch it, `proc.stdout` comes back `None`,
  and the caller dies later on `.strip()`. `_git`'s three carefully-separated
  except clauses (`CalledProcessError` / `TimeoutExpired` / `Exception`) were
  all bypassed.

  **9 call sites** fixed — `tools/_git.py` ×2, `service_installer.py` ×5,
  `cli/init.py` ×1, `scripts/evidence_receipt.py` ×1 — all now passing
  `encoding="utf-8", errors="replace"`.

  ⚠ **`local_git_paths_tracked` was already correct and is untouched**: it uses
  `_git_bytes` with an explicit `.decode("utf-8", errors="surrogateescape")`.
  The hazard had been recognised for `ls-files` and not generalised, which is
  the exact shape of gap a convention-without-a-test produces.

### Added

- `tests/test_subprocess_encoding_guard.py` — an AST guard failing on any
  `run`/`Popen`/`check_output`/`check_call`/`call` that passes
  `text=`/`universal_newlines=` without `encoding=`. Proven non-vacuous both
  ways: the detector is parametrized over known-good and known-bad snippets
  through the **same function** the repo-wide check uses, and stashing this
  release's `src/` and `scripts/` changes fails it with all 9 sites named.

  `tests/` and `unused/` are **exempt by name with reasons on the record**, not
  skipped — `tests/` drives git against fixture repos this suite creates with
  ASCII authors and paths, `unused/` ships to nobody. `KNOWN_UNENCODED` is an
  empty ratchet with its own anti-rot test, so a listed gap that gets fixed must
  be removed rather than decaying into a permanent exemption.

⚠ **Invisible to CI and to any UTF-8 development box.** CI is Linux. The only
population that hits this is Windows users, which is why the convention could
not be maintained by noticing and why the sweep found 9 sites rather than 1.

No INDEX_VERSION, tool-count, or wire-format change.

## [1.121.0] - 2026-08-03 - search_sections stops paying for bytes the caller can't use (#101)

Reported by @vondecron, with a per-field byte table that made the fix
mechanical: a default result row spends most of its bytes on fields an agent
cannot act on, and carries no body text, so even a perfect top hit costs a
second `get_section` call.

Three opt-in knobs on `search_sections`, all defaulting to today's behavior:

- **`compact=true`** drops `repo` (already in the envelope), `parent_id`
  (derivable from `id`), `children`, `byte_start`/`byte_end`, `content_hash`,
  `inline_code`, `references` and `code_blocks`; drops `tags` when empty; drops
  `summary` only when it is byte-identical to `title`. Per-row `_freshness`
  survives only when it is NOT `fresh` -- an all-fresh result set is what
  `_meta.freshness` already reports, but a single stale row is a signal the
  caller needs.
- **`fields=[...]`** is an explicit whitelist and wins over `compact`. `id`
  always survives; a row nothing can follow up on is not a saving.
- **`snippet_bytes=N`** inlines the first N bytes of each section body as
  `snippet`, so a confident top hit needs no round-trip. UTF-8 safe (never
  splits a codepoint, which matters for the CJK corpora jdoc indexes) and sets
  `snippet_truncated: true` when it cuts.

Measured on this repo's own docs at `max_results=10`: **1,989 chars/row
default, 319 compact (-84%), 431 compact + `snippet_bytes=200` (-78%, and the
`get_section` hop is gone)**.

Two ordering constraints the implementation is built around. Projection runs
**after** every filter and after scoring, because those consumers read fields
compact drops (`min_byte_length` reads `byte_start`/`byte_end`, and it still
works under `compact=true` -- there is a test). And in a `repo_group` fan-out
`compact` deliberately **keeps `repo`**: dead weight in a single-repo response,
the only thing telling two members' rows apart in a fused one.

`_meta.tokens_saved` is now computed on the **served** payload rather than on
the pre-projection rows, so the number describes what the caller received.

Not adopted: jcodemunch's interned `#MUNCH/1` wire format, which the reporter
raised as prior art. That is a wire-format change, and the 1.x contract forbids
changing a tool response's JSON shape for existing consumers. `compact`/`fields`
reach the same saving additively.

New `retrieval/projection.py`. Tests `tests/test_v1_121_0.py` (20, including a
guard that the default response stays byte-identical). Suite 2008 passed / 6
skipped. Additive/1.x, no INDEX_VERSION or tool-count change.

## [1.120.0] - 2026-07-29 - retirement is commit-scoped, and the proof is independent (#95)

Closes the coordinated-retirement arc that ran through #80, #88, #89, #90, #93
and #95, all of it originated by @rknighton. The `[1.115.0]` entry below records
the QA-01/QA-03 work and the #89 corrections; this entry covers what landed after
it, and the independent verification the release was held for.

**Independently re-verified, not self-certified.** QA-15 and QA-17 were run
together against a frozen commit on Linux by the reviewer who wrote the harness
and found the original defects, in a clean detached checkout inside an isolated
container (no network, capabilities dropped, `no-new-privileges`), with the
post-test tree identical and `git status --porcelain` empty. Result: **10 passed,
2 skipped, 0 failed**, the full collection of both files. The 2 skips are the
`_PAIR_LOCK_API` cases, which apply only to the canonical-order pair-lock design
and stay inapplicable while Path A stands. `test_three_processes_keep_one_lock_inode`
**executed rather than skipping**, which is the reason Linux was the platform
that mattered. His pre-registered harness passed **7 of 7** at sha256
`88381e18f8463617349df506cc2569d54968938b0904d73f56077473d33a5f6`, byte-identical
to the copy we downloaded and ran ourselves.

The acceptance criteria predated any implementation, so the gate could not be
reshaped to fit the fix.

### Fixed

- **Final retirement authority was not commit-scoped (QA-19, High).** Retirement
  could commit using a retained-handle proof that had gone stale after it was
  taken, record-path existence could be mistaken for authority from the same
  publication, and record cleanup could remove a *different* publication than
  the one it proved.

  At every successful commit the retained handle is now loadable and matches the
  authoritative final proof, and a retained-handle change before that commit
  forces re-proof or a fail-closed non-`retired` result. The final gate is
  authorized by the exact current retirement publication rather than by a record
  path existing. Every retirement-record mutation is lock-coordinated,
  revalidated, and conditional on the intended publication, so an older
  completion cannot remove a newer one. Authoritative record-lock failure fails
  closed and can neither enter an unlocked critical section nor permit a
  deletion. Every non-`retired` reconciliation outcome leaves the retiring index
  loadable.

- **Public deletion could wait about a second on a retirement-record lock
  (QA-23).** Public target-lock and record-lock contention now return a prompt,
  typed, retryable `index_lifecycle_busy`. An MCP call that blocks on a lock is
  indistinguishable from a hang to its caller. Internal coordinated retirement
  keeps its bounded wait, where waiting is mid-protocol and correct. The public
  path never enters the guarded route: it supplies neither
  `retirement_publication` nor `expected_fingerprints`, and its record-lock
  coordination runs at `timeout_seconds=0.0`.

- **Normal deletion did not preserve the index lockfile (QA-21)**, now fixed with
  a non-vacuous Linux proof.

- **Contention intent was inferred rather than stated (QA-25).** Two tests
  required opposite behaviour on the same lock while leaving `lock_wait` to the
  default, so no default could satisfy both. Every contention-sensitive caller
  now states whether it waits or refuses. The default stays `False`, which is a
  data-loss argument rather than a preference: a caller that forgets to say gets
  the refusing behaviour, preserving the guarantee that both participating
  indexes are never simultaneously absent.

- **A missing or unreadable entry record could be treated as authority.** It now
  never is: no primary unlink, a non-`retired` result, and a loadable retiring
  index.

### Added

- **A public `reason_code` vocabulary**, documented in `SPEC.md` and protected by
  a runtime drift test, so the codes a caller branches on are a contract rather
  than an implementation detail.

- **Durable, recoverable retirement records.** Interrupted retirements are proven
  recoverable by **real-process interruption** rather than mocked exceptions:
  a child process exits inside the record lock and a fresh process acquires the
  same lock and completes recovery.

- **`package-smoke` CI job** (#99). Every other test runs against an editable
  source tree, so a packaging fault could not fail them. This builds the wheel,
  installs it into a clean environment, and exercises public delete against the
  installed artifact from a directory with no `src/` reachable. The smoke script
  refuses to run if it imported from a source tree, because without that guard it
  could pass by testing `src/` again.

- **Machine-generated evidence receipts** (#100). Each matrix job emits a receipt
  from the run itself, so the commit named in a summary is the commit the numbers
  came from, and summaries are generated rather than transcribed. Counts come
  from `pytest --junitxml`, which is built in, so producing evidence adds no
  dependency. Two honesty guards: a dirty working tree is recorded and surfaced,
  and a summary spanning more than one commit says so instead of averaging runs
  into a figure that describes no candidate.

- **An exhaustive wait-policy guard** (#98). Every production `delete_index` call
  must pass `lock_wait` explicitly or be named with the reason it cannot matter,
  so a newly added caller cannot arrive with no stated policy.

### Changed

- **CI reports each matrix job independently** (QA-24). A single ubuntu failure
  was cancelling all four Windows jobs, so a frozen review commit carried no
  Windows result at all while the checks panel showed eight failures where there
  was one. An external reviewer cannot verify a per-platform claim against a
  cancellation.

### Compatibility

Additive under the 1.x contract. No tool added, removed, or renamed. No wire
format change. `INDEX_VERSION` stays at **3**, so **no reindex is required**.

### Known and deliberate

Two behaviours are documented decisions rather than defects, both recorded on
`ROADMAP.md` with close conditions and the reviewer's credit:

- The internal record lock acquires without a deadline. This is **not
  Windows-only**: POSIX `flock(fd, LOCK_EX)` without `LOCK_NB` blocks
  indefinitely too, so any bound would have to cover both platforms. The exposure
  is availability rather than authority, since a blocked caller cannot authorize
  a deletion while it waits, and legitimate holds measured 3.02 ms at 2 MB.
- An unreadable retirement record is inert but persists. If the record's identity
  cannot be established there is no verified publication to act on, and unlinking
  anyway would mutate retirement state without proving it is the intended
  publication, which is the class of problem QA-19 exists to prevent. It is
  disclosed as `{"record_state": "unreadable"}` rather than hidden, and a later
  valid `begin_retirement` for the same slot replaces it.

### Suite

1972 passed / 9 skipped on Linux, 1967 passed / 14 skipped on Windows, across
Python 3.10 through 3.13. The five-test difference is POSIX-only coordination
tests, which is exactly why a Windows pass is never read as verifying a locking
contract.

⚠ **Version note.** This work was tracked throughout as the `[1.115.0]` CHANGELOG
heading, which master deliberately skipped to reserve the number for this branch.
It **ships as 1.120.0**: `pip install jdocmunch-mcp` resolves to the highest
version, so publishing 1.115.0 after 1.119.0 would ship it into a version nobody
receives by default. The `[1.115.0]` entry stays as the historical record of the
branch's work.

## [1.119.0] - 2026-07-24 - a rebuild underneath a scan cannot prove absence (5th refusal rule)

Suite parity with jcodemunch-mcp v1.108.168.

### Fixed

- **Absence evidence could be minted over an index that was being rewritten.**
  v1.117.0 shipped four refusal rules for absence proofs — only `absent` proves
  absence; `low_confidence`/`degraded` do not; a stale index does not; a
  truncated index does not. None covered an index being **rewritten while the
  scan reads it**.

  Index staleness here is `source_dirty`, which reports that the *source* moved.
  It is blind to a reindex that rewrites sections under an unchanged tree, so
  such a scan reported `index: "fresh"`, reached `absent`, and handed back a
  citable `absent:<sha>` ref. That matters more in jdoc than in its siblings:
  sections are scored through a lazy content loader that reads body text from
  disk at scan time, so a rebuild mid-scan can move the very bytes being ranked.

  Zero results plus a detected rewrite now yields `degraded` instead of
  `absent`. Because `degraded` already cannot prove absence, the fifth rule
  falls out of the existing "only `absent` proves absence" check — there is no
  parallel rule to drift. `absence_refusal` names the rebuild rather than the
  generic state.

- **`channels.index` gains `"rebuilding"`**, disclosed on **every** state, not
  only the refused one: a caller reading an `ok` result still deserves to know
  the index moved under it. Only the absence *claim* is withheld — a scan that
  returned sections still returns them.

### Notes

- Detection is a filesystem signal (`DocStore._stamp_load_provenance` stamps the
  monolith path + mtime at both load return points;
  `retrieval.verdict.index_changed_since_load` re-stats it), deliberately **not**
  in-process reindex state, which cannot see a rebuild driven by a separate
  watcher process.
- **Unknown is not changed**: an index with no stamped provenance (a test
  double, a hand-built `DocIndex`) reports unchanged rather than degrading every
  verdict.
- Byte-identical for existing callers when nothing is rebuilding. NO new tool,
  NO tool-count or `INDEX_VERSION` change. New `tests/test_v1_119_0.py` (13).

## [1.118.0] - 2026-07-24 - lexical query no longer lowercased before tokenizing (#91 follow-up)

Reported by @tetiz123 while validating the v1.114.1 CJK tokenizer on a real
111-document / 2,053-section Korean corpus (the fix held: no reindex, and the
lexical channel went from returning nothing to being their best ranker). While
measuring, they found a second, unrelated defect with a one-line cause.

`DocIndex._lexical_search` computed `query.lower()` and handed that to the
scorer. But `bm25.tokenize` inserts CamelCase boundaries BEFORE it lowercases,
so the two sides of the match disagreed for any identifier that carries case:

    document side  tokenize("OvertimeService")  -> ['overtime', 'service']
    query side     tokenize("overtimeservice")  -> ['overtimeservice']

Every code-identifier query — the one thing a keyword ranker should be
unbeatable at — scored 0.0 and returned a silent empty list. It is silent
rather than an error because the Stage-A posting prune tokenizes the ORIGINAL
query, so candidates survive the prune and then each one scores 0. CamelCase
(`OvertimeService`) and acronym-plus-suffix (`HCA060T`) identifiers were hit;
underscore-separated names (`SPM_NOTIFICATION`) were not, because the delimiter
is case-independent.

Fix: pass the raw query to the scorer. `tokenize` lowercases internally after
the de-camel step, so feeding it the original text is both correct and
redundant-work-free. `_score_section`'s first argument is renamed accordingly;
`query_words` (the tag kicker) still uses the lowercased set, since tags are
matched case-folded. Consumer-layer only, no reindex: `tokenize` runs over
stored content at scoring time.

New `tests/test_v1_118_0.py` (7): the tokenizer asymmetry at the root, plus
end-to-end lexical retrieval for CamelCase / acronym / repository-suffix
identifiers, an underscore control, and a lowercase-prose control that must not
regress. Additive/1.x, no INDEX_VERSION or tool-count change; suite 1831.

Shipped from MASTER as a patch (like 1.114.1 / 1.114.2 / 1.116.0 / 1.117.0)
while `coordinated-retirement` (1.115.0) stays HELD for rknighton's
re-verification; on merge, resolve version conflicts to the higher number and
keep all CHANGELOG entries.

## [1.117.0] - 2026-07-24 - absence evidence (handoff/v2 phase 3, suite parity)

Suite parity with jcodemunch-mcp v1.108.166 (jcodemunch-mcp#377 phase 3, design
by @mightydanp). A zero-result section search can now be cited as evidence in a
handoff. Under v1/v2 it could not: nothing was served, so there was no id to
reference. But "we searched the complete, fresh, non-truncated index and it is
not there" is exactly the claim an audit most needs attested.

`retrieval/verdict.build_verdict` already reports state (`ok` / `low_confidence`
/ `absent` / `degraded`), scan counts, per-channel status, coverage, and a
scorer pin. A search whose verdict is `absent` now surfaces a citable ref;
passing it to `finalize_handoff` attests the absence. Because jdoc's default
`meta_fields` strips `_meta` entirely (the v1.104.0 lesson), the ref rides in
`_meta.absence_evidence`, re-attached AFTER filtering so the token-efficient
default cannot delete a token the agent needs to cite.

The refusal rules are the feature, adopted as proposed: only `absent` proves
absence; `low_confidence` and `degraded` do not; a stale index does not; a
truncated index does not. A refused scan is still recorded, so citing one
returns the reason (`refused_absence`, or `refused_absence_claims` naming the
claim) rather than a bare unknown-ref error. The rendered proof carries the
tool and query, the scope it was not found in, sections and documents scanned,
channel status, coverage with exclusion counts, and the scorer. Unknown
coverage is disclosed as unknown, never rendered as a complete scope.

Refs are content-addressed over `(tool, repo, query, scope)`. Session-scoped,
in-memory, capped, never on disk. Receipt gains `absence_attested` when cited.
Additive/1.x, no INDEX_VERSION or tool-count change. Tests
`tests/test_v1_117_0.py` (23, one per refusal rule); suite 1824.

## [1.116.0] - 2026-07-23 - claim-scoped evidence (handoff/v2 phase 1, suite parity)

Claim-scoped evidence, suite parity with jcodemunch-mcp v1.108.165
(jcodemunch-mcp#377 phase 1, design by @mightydanp). A handoff section may now
carry caller-authored `claims`, each with its own `evidence_refs`. v1 proved a
cited ref was retrieved this session but never bound it to a sentence: refs
landed in one global block at the end of the body.

New `_validate_claims` takes `{id, statement, evidence_refs, classification?}`.
Ids are unique across the WHOLE handoff, not per section, since the id is the
citation anchor and two sections owning one id would make a citation ambiguous.
Statements and classifications are preserved verbatim; the server never
rewrites one. Each claim's refs are attested separately through the unchanged
`_validate_evidence`, so an unknown ref returns `invalid_claims:
[{claim_id, unknown_refs}]` and names the claim that cited it instead of
vanishing into one global failure list. `render_handoff` prints the claim as a
`###` heading with its evidence indented beneath.

Three decisions carried from the jcm implementation:

- The input picks the contract. No claims anywhere means the schema string
  stays `jdocmunch.handoff/v1` and the body is byte-identical to what v1 rendered;
  `claims_attested` is omitted from the receipt rather than reported as `0`.
  Any claim promotes the handoff to `jdocmunch.handoff/v2`.
- Claims can satisfy `evidence_refs`: the top-level list may be empty when
  claims carry refs, so a caller who scoped everything to claims need not
  restate it. Strictly more permissive; no existing call changes.
- Claim refs join the canonical evidence index, caller order first, so a v1
  consumer reading a v2 handoff still sees every reference where it expects.

Section `content` becomes optional only for a section carrying claims.
Additive/1.x, no INDEX_VERSION or tool-count change.

Known limit, disclosed on the tracking issue before anyone builds against it:
phase 1 does not narrow what counts as a match. Attestation still accepts a
broader reference than the claim, so citing a whole document attests
even when only one unrelated member of it was served. Narrowing that is phase
2 (evidence receipts), which is deferred.

Tests `tests/test_v1_116_0.py` (18, incl. the byte-identical v1 guard); suite 1801.
**Shipped from MASTER as a patch (like 1.114.1 / 1.114.2) while
`coordinated-retirement` (1.115.0) stays HELD for rknighton's re-verification.
Version 1.115.0 is deliberately skipped here so the held branch keeps it; on
merge, resolve version conflicts to the higher number and keep all CHANGELOG
entries.**

## [1.115.0] - 2026-07-22 - QA-01/QA-03: coordinated & recoverable retirement, truly read-only report (#88)

The remaining two findings from @rknighton's #88 adversarial QA.

**QA-01 (High):** every retirement path proved the relationship, rechecked it,
then deleted — and an index that changed between the recheck and the physical
removal was still removed under the stale decision. `DocStore.delete_index`
now accepts proof-time `expected_fingerprints` (sha256 of each handle's
monolith, retiring AND retained) and re-verifies them inside the deletion
boundary, before any removal. A mismatch raises `RetirementConflict` with
nothing touched; the three retirement sites (legacy apply, supersession,
exact-dedup graduation) report it as `legacy_reconcile_conflict`,
`supersession_conflict`, and the new `graduation_conflict`, each with a
`changed_handles` list and both indexes kept.

**Recoverability (QA-01/QA-02):** a durable retiring record
(`<owner>/.retirements/<name>.json` — retiring + retained handles,
fingerprints, family, start time) is written before the destructive step.
Removed on success and on conflict; kept when cleanup fails, so pending work
survives a crash as a discoverable fact (`pending_retirement: true` in
cleanup-incomplete responses). A refresh of a retiring handle cancels the
pending retirement rather than racing it, and `delete_index` clears the
record once the primary record is gone.

**QA-03 (Medium):** `legacy_reconcile="report"` is documented as proof-only
but ran the full refresh first, rewriting the legacy index whenever source
files changed. Report now diverts before the refresh and proves from stored
snapshots plus live Git evidence: both indexes certified clean at one SHA and
the live checkout clean at that same SHA — three clean legs at one commit
mean the stored snapshots describe the live tree, no refresh needed. Zero
writes on every outcome; responses carry `_meta.read_only: true`. A genuinely
uncertified legacy index reports `legacy_reconcile_uncertified` honestly
(apply, which refreshes under C.2 intent, remains the certify-and-retire
path).

**Pre-production corrections (#89, @rknighton):** the branch QA pass found
the coordination above still left a proof-to-capture gap and an
unverified recovery record; both fixed before this release shipped.

- **QA-06 (High):** the three retirement paths now run one coordinated
  destructive step — fingerprints captured FIRST, decisive proof re-run on a
  reload the token covers, then the guarded delete verifies the fingerprints
  at entry AND immediately before the primary record is removed (a concurrent
  save or direct delete of the retained peer mid-cleanup now conflicts with
  every index still loadable). A missing/unreadable fingerprint fails closed
  (`None` never authorizes), and `delete_index` holds the same cross-process
  write lock as the save paths — every writer and direct delete of a handle
  joins one lifecycle coordinator. Only the target handle is ever locked, so
  cross-handle lock ordering (and its deadlock surface) never arises.
- **QA-07 (Medium):** `begin_retirement` returns a durable publication
  receipt (fsync'd record, per-publication-unique temp name — two
  same-process publishers can no longer collide on one PID-based temp path)
  and cleanup never starts without it; a failed publication reports
  cleanup-incomplete with nothing removed. `pending_retirement: true` is
  claimed only when the record actually exists, and the save paths cancel a
  pending record only AFTER their atomic replace lands (a failed save
  preserves the record).
- **QA-08:** a record whose retiring index no longer exists is a completed
  retirement — self-healed, never reported pending. **QA-09/QA-10** (policy):
  a rewrite or direct delete of the RETAINED handle voids any record naming
  it as retained (fail-visible; the next reconcile re-proves). **QA-11**
  (contract): record publication is fsync'd, so the receipt survives sudden
  power loss. **QA-15:** the POSIX write lock re-verifies its inode after
  acquisition, so lockfile deletion can't split coordination across two
  inodes.

**Completion QA (#90, @rknighton):**

- **QA-17 (High):** pair coordination previously ended at the final
  fingerprint check — a retained-peer delete landing between that check and
  the primary unlink could still leave both indexes absent. The retirement
  record is now the PAIR coordination point: the guarded delete executes its
  final gate (fingerprint re-verify, record-existence check, primary unlink,
  record removal) under a lock on its own retirement record, and any delete
  first voids the records naming its target as retained THROUGH that same
  lock (bounded wait) before touching anything. Void lands before the gate →
  the gate finds the record gone and conflicts, keeping the retiring handle.
  Gate already closed → the retained-peer delete is refused (returns False;
  a retry succeeds as soon as the gate opens, normally milliseconds). No
  interleaving finishes with both participating indexes absent, and no
  caller ever blocks on two locks — the single-handle lock design (and its
  absent deadlock surface) is preserved.
- **QA-18:** corrected below — the #89 harness claim now states the exact
  results instead of "pass in full."

**Issue #95 merge-closure candidate:** retirement publication is now
commit-scoped: record creation, replacement, and removal are coordinated, final
authorization requires the exact current publication, and fingerprints are
re-proved after retained-handle coordination. Public `delete_index` makes one
nonblocking lifecycle-coordination attempt while internal retirement keeps its
bounded wait; successful deletion preserves the stable per-index lockfile.
The public deleted, missing, and lifecycle-busy results have one authoritative
runtime vocabulary, with a `SPEC.md` table and drift guard. QA-25's explicit
caller wait policy and nonblocking default were preserved and independently
verified, not redesigned.

Additive and 1.x-compatible: new defaulted kwarg, new exception only raised
when that kwarg is passed, new response keys, no INDEX_VERSION bump. Tests:
`tests/test_v1_115_0.py` (10) + `tests/test_v1_115_0_qa89.py` (10) +
`tests/test_v1_115_0_qa90.py` (4); @rknighton's `qa_adversarial_test.py`
passes 8/8 verbatim. His #89 `qa_blockers.py` passes 9/9; `qa_process.py`
passes 5/6 — the one flip is `test_observation_direct_retained_delete`, his
explicitly-labeled current-behavior observation, which now asserts pre-#89
behavior by design (the QA-10 policy voids the record on a retained-handle
direct delete). His #90 `qa_atomic_gap.py` both-indexes-absent state is
unreachable: the mid-gate retained delete is refused, so the harness stops
at its delete-returns-True assert while the invariant it protects holds.
## [1.114.2] - 2026-07-23 - canonical handoff contract: finalize_handoff + munch://handoff/<id> (suite parity, jcodemunch-mcp #374)

New tool `finalize_handoff` (`jdocmunch.handoff/v1`) + resource
`munch://handoff/<id>` — suite parity with jcodemunch-mcp v1.108.162. A
multi-step documentation audit ends with one authoritative, server-owned
Markdown handoff: the assistant authors the analysis; the server
deterministically assembles the caller's sections plus optional named
appendices (each exactly once, duplicates rejected), validates every
`evidence_refs` entry against the session's actual retrieval record
(section ids and doc paths served by `search_sections` / `search_titles` /
`get_section` / `get_sections`, recorded at the response chokepoint; unknown
refs fail closed with an `unknown_refs` list), persists session-scoped in
memory, and returns a compact receipt `{handoff_id, resource_uri, sha256,
length, canonical: true}`. The resource serves the immutable body with
byte-identical repeated reads; `canonical: true` is advisory metadata only.
No character limit; never writes to the documentation corpus; standard tier;
`readOnlyHint: false`. Tool count 63 → 64. Additive/1.x, no INDEX_VERSION
bump. Tests `tests/test_v1_114_2.py` (15).

## [1.114.1] - 2026-07-23 - BM25 tokenizer: Unicode word splitting + CJK character bigrams (#91)

Reported by @tetiz123. The BM25 split regex was `[^a-z0-9]+`, so every
non-ASCII character acted as a separator: Korean/Japanese/Chinese content
produced zero tokens (the lexical channel contributed nothing, and installs
without an embedding provider had no working search at all for those corpora),
and accented Latin was mangled (`café` → `caf`). The module docstring claimed
Unicode word boundaries; the implementation now actually delivers them.

The tokenizer splits on Unicode word boundaries (`[\W_]+`), keeps accented
Latin intact, and expands CJK runs (Hangul, Hiragana/Katakana, Han) into
overlapping character bigrams — CJK has no whitespace word boundaries, and
since index time and query time share the same expansion, bigram overlap is
the match signal. Mixed-script tokens (`초과근무OvertimeService`) split
cleanly; CamelCase/snake_case handling, URL expansion, frontmatter/fence
scrubbing, and English stop-words are unchanged, and pure-ASCII corpora
tokenize exactly as before. `search_titles`'s private ASCII-only tokenizer
gets the same treatment via a new shared `word_tokens` helper.

No reindex needed: BM25 tokenizes stored section content at scoring time, so
existing indexes pick up CJK-capable lexical scoring immediately.

## [1.114.0] - 2026-07-22 - QA-04/QA-05: disclose failed Git verification, complete the result-code contract (#88)

@rknighton's follow-up QA on #88.

**QA-04 (Medium):** `doc_resolve_repo` returned the same ordinary not-found
response whether Git confirmed a path as non-Git or Git verification failed
outright (missing binary, timeout, permissions). A failed verification now adds
a structured `git_verification` block (`verified: false`, reason code
`git_verification_unavailable`) and a hint explaining that worktree-based
canonical-index discovery was skipped. The provisional-creation path is
unchanged: `index_local` still works in this state and quarantines the new
index as provisional.

**QA-05 (Low):** SPEC.md claimed a complete, drift-guarded result vocabulary,
but the read-time resolver emitted reason codes written as inline string
literals (e.g. `unique_location_candidate`) that bypassed the guard's
STATUS_*/REASON_* attribute scan. All twelve resolver codes are now module
constants, documented in a new `worktree_resolution.reason_code` table, and a
new AST guard rejects any future inline `reason_code` literal in src.
Related corrections in the same pass:

- `provisional_cap_exceeded` and `legacy_reconcile_not_applicable` are
  documented as top-level `error` codes — the field where they are actually
  returned — instead of reason-code table rows.
- USER_GUIDE.md documents the `legacy_reconcile="report"|"apply"` workflow.
- The v1.108.0 changelog date is corrected (2026-07-28 → 2026-07-20).

Additive and 1.x-compatible: one new response block on an existing error path,
no tool or schema change, no INDEX_VERSION bump. Tests:
`tests/test_v1_114_0.py` (7); the attached `test_remaining_qa_findings.py`
harness passes 3/3 without weakened assertions.

## [1.113.0] - 2026-07-22 - QA-02 contained fixes: retirement delete result is authoritative (#88)

@rknighton's adversarial QA on the reconciliation lifecycle (#88) found three
reproducible gaps. This release ships the two contained QA-02 fixes; the
QA-01 refresh/retirement coordination and QA-03 read-only report follow in a
dedicated coordinated-retirement release.

- **Exact-duplicate graduation honors the delete result.** The
  identity-plus-hash-proven duplicate path in `_resolve_graduation`
  (`tools/index_local.py`) called `store.delete_index(...)` and ignored the
  return, reporting `reconciled` + `removed_handle` even when removal returned
  `False`. It now checks the result: on a failed removal it reports the new
  recoverable `graduation_cleanup_incomplete` reason code, keeps both indexes
  discoverable, and never emits a `removed_handle` for a loser that still
  exists. The happy path is unchanged.
- **Partial cleanup stays discoverable and retryable.** `DocStore.delete_index`
  (`storage/doc_store.py`) unlinked the primary `<name>.json` record FIRST,
  then removed the content cache and sidecars. If a later removal raised, the
  index was already un-loadable, so the documented retry could not find the
  handle. The primary record is now removed LAST — content cache, summary, and
  sidecars go first — so any mid-cleanup failure leaves the index fully
  loadable and the retry succeeds.

New `REASON_GRADUATION_CLEANUP_INCOMPLETE` in `_worktree_corpus.py`, added to
the B4 vocabulary drift-guard (`test_v1_106_0.py`) and the published
`SPEC.md` status/reason_code table. Additive/1.x — no tool add/rename, no wire
break (the failed-delete case previously mis-reported success), no
`INDEX_VERSION` bump. Tests: `tests/test_v1_113_0.py` (4). QA-01/QA-03 remain
open on the #88 tracker for the coordinated-retirement build.

## [1.112.0] - 2026-07-21 - tool-surface schema receipt in session stats (suite parity, jcodemunch-mcp v1.108.153)

`get_session_stats` now carries an advisory `tool_surface` block: visible vs
catalog tool counts (after `JDOCMUNCH_TOOL_PROFILE` + `JDOCMUNCH_DISABLED_TOOLS`
filtering), estimated schema tokens for each, `schema_tokens_avoided` by the
active profile, and the top-15 heaviest tool schemas. Estimated at the meter's
bytes/4 scale over the `{name, description, inputSchema}` serialization. jDoc
has no Counter surface, so the block carries `profile` but no `surface` key.
Read-only, computed inline on the stats call only, nothing persisted; a probe
failure omits the block rather than failing the call. Additive/1.x — no new
tool, no schema change, no INDEX_VERSION bump. Tests: `tests/test_v1_112_0.py`
(6).

## [1.111.0] - 2026-07-21 - runtime identity resource (suite parity, jcodemunch-mcp#371)

New MCP resource `munch://runtime/identity` — a read-only
`munch.runtime.identity/v1` JSON document giving multi-agent harnesses process
provenance for this server instance: `schema`, `product`, `version`,
`transport`, `pid`, `process_start {value, source}`, `instance_id`, and an
optional `launch_id` echo. `process_start` is OS-derived when obtainable
(Windows `GetProcessTimes`; Linux `/proc/self/stat` starttime + btime) with
`source: "os"`; when the OS probe is unavailable the value is the module's own
first-read clock, disclosed as `source: "self_recorded"` — never presented as
OS evidence. `instance_id` is a uuid4 minted once per process lifetime, so a
restart (even with a reused PID) yields a new identity. `launch_id` echoes
`JDOCMUNCH_LAUNCH_ID` (fallback `MUNCH_LAUNCH_ID`) and is omitted when unset.
Deliberately excluded: command lines, env, cwd, hostnames, corpus paths, task
data. Delivered as a resource, not a tool — no tool-count or schema change and
zero cost when unused; on-demand read only, no background or network behavior.
Additive/1.x. New module `runtime_identity.py`; tests `tests/test_v1_111_0.py`
(11). Same contract ships in jcodemunch-mcp v1.108.152 and jdatamunch-mcp
v1.22.0.

## [1.110.0] - 2026-07-21 - Part C.2: explicit-intent legacy reconciliation (#87)

The final build of the #80 identity arc: proving a genuine pre-1.102
fieldless legacy index redundant against its modern peer, and retiring it —
only ever under explicit caller intent, behind the same hard Git proof gates
as the modern supersession path.

- New `index_local(legacy_reconcile="report"|"apply")`. `report` proves
  readiness without changing anything; `apply` repeats the proof immediately
  before the only destructive step. Omitted (the default), an ordinary
  refresh stays exactly what it was: backfill-only, never retires.
- The explicitly selected legacy handle is the only possible loser. The
  operation requires an explicit `name=`, a handle that is fieldless at call
  start, a full refresh, default `worktree_mode`, and confirmed Git lineage;
  any miss refuses fail-closed (`legacy_reconcile_not_applicable`) with no
  write.
- Retirement proof: exactly one non-provisional modern peer matching the
  verified corpus identity (lineage + relative root + durable selection),
  both indexes clean and certified at the same commit, and every
  selected-handle path present in the peer with the same stored hash — a
  missing hash is unproven, never assumed. Zero peers reports
  `legacy_reconcile_no_modern_peer`; several report
  `legacy_reconcile_ambiguous`; nothing is ever removed on a failed proof.
- Basename disclosure (`legacy_index_present`) never enters the proof set
  (LC2-02): identity is matched on verified lineage evidence only.
- `apply` reuses the #86 retirement primitive: final recheck immediately
  before deletion (`legacy_reconcile_conflict` on drift, nothing removed),
  loud + idempotent cleanup failure (`legacy_reconcile_cleanup_incomplete`),
  leftover sidecars disclosed. The peer is never touched; the success
  response returns its handle with `removed_handle`/`removed_file_count`.
- Under C.2 intent the selected handle deliberately stays fieldless (no
  identity backfill), so a retry after any mid-flight failure still passes
  the fieldless-at-call-start gate. Backfill remains the ordinary refresh's
  job.
- Nine new reason codes, all additive, in the B4 drift guard and the
  published SPEC.md vocabulary table (the #84 contract).
- Tests: `tests/test_v1_110_0.py` (12; real Git repos + linked worktrees,
  peer verified byte-for-byte across apply, drift + cleanup-failure rows).

Additive/1.x: new optional kwarg + new response keys only; calls without
`legacy_reconcile` are byte-identical. No INDEX_VERSION bump.

## [1.109.0] - 2026-07-21 - modern verified-snapshot supersession (#86)

The dedicated modern-snapshot follow-up to the #80 identity arc. When a
provisional and an established index represent the same verified corpus at
different certified commits, Git ancestry now resolves them — behind proof
gates that keep every other pair untouched.

- **MS-02 — strict-ancestor provisional retires.** When the provisional's
  snapshot is certified clean at a valid commit, still current in its
  checkout, and Git proves it a strict ancestor of the established index's
  certified snapshot, the older provisional is retired (loser only; the
  established index is byte-for-byte unchanged) and the established handle
  returned. Reason code `superseded_by_established` carries both SHAs, the
  relationship, and `removed_handle`/`removed_file_count`. A final
  identity/candidate/generation recheck runs immediately before the one
  destructive step; any drift returns `supersession_conflict` with nothing
  removed.
- **MS-01 — descendant provisional never supersedes.** The established index
  is never replaced, retargeted, or aliased automatically. Reason code
  `provisional_newer_than_established` reports both SHAs and the explicit
  completion path: refresh the established handle from this checkout, then
  re-run — exact deduplication (v1.108.0) finishes the job (MS-03).
- **MS-04 — every negative boundary preserved.** Equal hashes still use exact
  dedup; diverged, unordered (`ancestry` reported), unproven, dirty,
  uncertified, stale-snapshot, provisional-peer, and multiple-peer pairs keep
  both indexes. A cleanup failure is visible
  (`supersession_cleanup_incomplete`, or `cleanup_incomplete` +
  `leftover_files` on the success disclosure) and retries idempotently.
- **New `commit_ancestry` helper** (`tools/_git.py`): fail-closed, bounded
  git probes; any non-determination is `unproven`, never an ordering.
- **Published vocabulary table.** SPEC.md now carries the complete
  runtime-matched status/reason-code table (the #84 item-4 contract), with a
  test that fails if the runtime can emit an undocumented value.

Additive/1.x: four new reason codes (drift-guarded + published), new response
keys, no tool/schema change, no INDEX_VERSION bump. Tests:
`tests/test_v1_109_0.py` (11, real Git repos + linked worktrees). Full suite
1716 passed.

## [1.108.0] - 2026-07-20 - C.1 hardening: hash-proven duplicates, complete cleanup, honest listings (#85)

rknighton's focused QA pass on the 1.107.0 graduation work reproduced four
gaps; all closed, his harness passing 4/4.

- **C1-01/C1-02 — exact-duplicate cleanup now requires content proof.** The
  reconcile auto-cleanup gated only on Git-verified identity plus path
  coverage, so a provisional index holding DIFFERENT content for the same
  paths could be removed as though it were a duplicate. A second destructive-
  safety gate now requires every retired file to exist in the surviving index
  with the same stored hash; a mismatch (or an unprovable hash) keeps both
  indexes and reports the new additive reason code
  `graduation_content_differs` with the differing files (capped at 20),
  the established handle, and a suggested next action. A successful
  reconcile response now also confirms what was removed (`removed_handle`,
  `removed_file_count`).
- **C1-05 — dirty state.** Exact path/hash equality still proves duplication
  regardless of Git cleanliness; differing dirty content is never removed
  (Git ancestry cannot order uncommitted snapshots).
- **C1-06 — hashes never replace the identity gate.** Hash equality without
  verified lineage never reconciles (explicit negative test).
- **C1-03 — controlled supersession: decided and deferred.** Supersession
  between fully certified, ancestry-ordered modern snapshots is accepted in
  principle but is NOT in this hardening pass; until it ships as its own
  focused build with atomic-failure coverage, different-content pairs remain
  separate and visible.
- **C1-07/C1-08 — complete cleanup of a retired index.** `delete_index` (and
  therefore reconcile auto-cleanup) now removes every index-owned auxiliary
  sidecar: `.embeddings.jsonl`, `.terms.json`, `.related.json`,
  `.boilerplate.json`, `.duplicates.json`.
- **C1-09 — identity version survives listings.** The summary sidecar and
  `list_repos` rows now carry `corpus_identity_version`, so a modern index is
  never presented as pre-1.102 legacy. A summary written before the key
  existed falls back to the monolith and self-heals on the next save.

Additive/1.x: one new reason code (covered by the vocabulary drift guard),
new response keys, no tool/schema change, no INDEX_VERSION bump. Tests:
`tests/test_v1_108_0.py` (7, adapted from the attached harness plus the
C1-05/C1-06 decided cases). Full suite 1705 passed.

## [1.107.0] - 2026-07-20 - provisional-index graduation (#80 Part C)

Part C of the local-index reconciliation arc: a provisional index (created
under failed Git verification in Part B) can now graduate when the proof
arrives, behind six security invariants so promotion can never be manufactured.

When a provisional index is FULLY refreshed (`index_local`, no `paths` subset)
and Git lineage is now CONFIRMED, one of:

- **Graduate in place.** No established index shares the identity, so the
  provisional is promoted: identity fields written, provisional flag cleared,
  it becomes a normal established index.
- **Reconcile (auto-cleanup).** An established index already holds this
  identity, so the provisional is the loser: it is removed and the established
  handle is returned, but ONLY after confirming the provisional's documents are
  a subset of the established index (no document loss). The established index is
  never modified.
- **Fail closed and stay provisional** when it would not be safe: more than one
  established index matches the identity (ambiguous), or the provisional holds
  documents the established index lacks (diverged, so it is never deleted).

The gate is the same positive proof #83 requires (confirmed lineage), never
weaker and never an accumulation of grey-area signals; provisional indexes are
excluded from the candidate set, so they never vouch for each other; promotion
is event-driven (a verifying refresh), never time-driven; and conflicts never
touch the established index. A subset refresh, a still-unverifiable refresh, and
any volume of provisional accretion never produce a graduation.

New pure `classify_graduation` helper plus graduation outcome vocabulary
(`graduated_verified`, `reconciled_to_established`, `graduation_ambiguous`,
`graduation_content_diverged`), all covered by the drift-guard. Tests:
`tests/test_v1_107_0.py` (13, including the adversarial invariant gate).
Additive / 1.x, no INDEX_VERSION bump. Deferred to a follow-on: pre-1.102
legacy physical-index merge (§4.3); Part B already discloses that case
(`legacy_index_present`).

## [1.106.0] - 2026-07-20 - reconciliation quarantine, quarantine-only (#80 Part B)

Part B of the local-index reconciliation arc (#80), the safe foundation the
Part C reconciler is built on. **Quarantine only, with no graduation path** —
a quarantined index stays quarantined until Part C.

- **Provisional stamp on failed Git verification.** When both git
  common-directory probes are *unavailable* (timeout, missing binary, or OS
  error — not a clean not-a-repository answer), `index_local` still creates the
  index (availability over a transient git failure) but stamps it
  `reconciliation_state = "provisional"` and discloses a structured
  `reconciliation` block on the response. A new `_git_probe` classifies the
  failure so a genuine non-Git corpus (git ran and said no) stays normal while
  only an unanswerable probe quarantines. New additive `DocIndex.reconciliation_state`
  (omit-when-empty; carried through save / incremental / summary sidecar /
  list_repos row; no INDEX_VERSION bump).
- **Authority-free while provisional.** A provisional index is excluded from
  worktree reuse candidates, so it can never become an `established_handle` or
  suppress creation of the real corpus. It carries no lineage key and never
  graduates in Part B — a refresh preserves the provisional state (no silent
  promotion via reindex).
- **Per-source_root provisional cap.** Creation beyond a small per-root ceiling
  fails closed with `provisional_cap_exceeded` rather than letting many
  marginal provisional indexes accrue silently.
- **`legacy_index_present` disclosure.** When a fresh index is created and an
  older (pre-1.102, identity-fieldless) index for a plausibly equivalent corpus
  exists, the response flags it so the duplicate is not silent and the caller
  can reindex the older corpus into the lineage system.
- **Vocabulary drift-guard.** A test asserts every Part B status / reason_code
  the runtime can emit is documented, keeping the public vocabulary honest
  until Part C publishes the complete runtime-matched table.

Graduation and reconciliation (promoting a provisional index to established,
merging pre-1.102 duplicates) are **Part C**, gated behind a single hard proof
gate — a genuine git-verified identity match, never an accumulation of
grey-area signals. Tests: `tests/test_v1_106_0.py` (10). Additive / 1.x.

## [1.105.1] - 2026-07-20 - consistent candidate-list bound on doc_resolve_repo (#84)

QA follow-up (@rknighton) on the 1.102.0 worktree-reuse work. On the
`doc_resolve_repo` not-found worktree path, the nested
`worktree_resolution.candidates` list correctly capped at five records with
`total_candidates` reporting the true count, but the top-level
`canonical_candidates` list returned every record found. Both public lists now
share the same five-record bound; the full number found stays reported via
`worktree_resolution.total_candidates`. One-line assembly fix in
`tools/resolve_repo.py` (reusing the shared `MAX_CANDIDATES` constant); the
resolver and every other response field are unchanged. Boundary regression
coverage added at exactly five and six records, plus the eight-record
reproduction and zero/one sanity cases (`tests/test_v1_105_1.py`, 5).
Additive/1.x; no INDEX_VERSION bump. Items 2 through 4 of the report are
policy decisions parked for the Part C reconciliation phase.

## [1.105.0] - 2026-07-19 - office document ingestion (.pdf/.docx/.pptx/.epub)

New optional extra: `pip install jdocmunch-mcp[office]` teaches local
indexing (`index_local` / `index-file` / the `watch` daemon) to ingest
PDF, Word, PowerPoint, and EPUB documents. Files are converted to
Markdown on-machine at read time via Microsoft's MIT-licensed markitdown
(local converters only — the cloud converters it offers are never
enabled, so no network request originates from conversion), then
sectioned, searched, and health-checked like any other doc. Converted
output is cached under the storage root (`.office_cache/`, keyed by
file-content hash + converter version) so refreshes never re-convert
unchanged documents; discovery applies a 25MB office-specific size cap
(binary sources run large while their extracted Markdown stays small).
Without the extra, office files are skipped at discovery with a distinct
coverage-report reason (`office_extra_not_installed`); `index-file`
returns a clean install hint. Live-source freshness reproduces the
conversion leg (cache hit for unchanged files) and falls back to the
stored mirror when conversion is unavailable. Deliberate boundaries:
tabular formats (`.csv`/`.xlsx`) stay with jdatamunch-mcp, and the
GitHub remote leg does not fetch office files — local-only. Additive/
1.x: base install is byte-identical, no INDEX_VERSION bump (office docs
enter an index on the next refresh like any newly-discovered file).
Tests: `tests/test_v1_105_0.py` (10).

## [1.104.0] - 2026-07-19 - advisory session token budget

Suite parity with jcodemunch-mcp v1.108.146. Set
`JDOCMUNCH_SESSION_TOKEN_BUDGET` to an advisory ceiling over response
tokens served (the context this server injects into the agent, counted at
the response chokepoint with the same bytes/4 estimate the savings meter
uses). Once the session crosses 80% of the limit, every response carries
`_meta.budget = {limit, spent, state}` (`approaching` at >=80%, `over` at
>=100%) — attached AFTER meta_fields filtering, so the warning survives
the token-efficient default that strips `_meta` (an advisory the default
config silently deletes would be no advisory at all). `get_session_stats`
gains `session_response_tokens` and, when configured, the `budget` block
in all three states. Never blocks, throttles, or truncates — awareness
only; hard caps belong to the gateway layer. Unset/`0` disables and the
wire is byte-identical. Additive/1.x; inline compute, no new background
or network behavior, no INDEX_VERSION bump. Tests:
`tests/test_v1_104_0.py` (9).

## [1.103.0] - 2026-07-19 - coverage contract on absence claims

Prompted by community feedback on the retrieval-verdict article: an
`absent` verdict backed only by scan counts lies by omission when files
were excluded at index time. A doc index now remembers what its discovery
walk left out, and an absence claim discloses it.

Index time: every full discovery walk of `index_local` (no explicit
`paths`) persists a coverage block on the index (`DocIndex.coverage`):
walk kind, files indexed, per-reason skip counts tallied at the existing
discovery skip sites (unsupported extension, oversize, gitignored, skip
patterns, secret files, symlink and traversal guards, stat/read errors),
the count of files that parsed to zero sections, and a UTC timestamp.
Incremental and subset (`paths`) saves carry the block forward unchanged;
the next full re-walk overwrites it (self-heals). No index-format version
bump: the field follows the established omit-when-empty convention, and
legacy indexes load with an empty block.

Query time: `search_sections` and `find_endpoint` attach a `coverage`
block to `absent`/`degraded` verdicts only, via the new
`index_coverage_meta` helper: generation metadata (`indexed_at`,
`index_version`, `git_head` first 12 when tracked), `files_indexed`,
`excluded` per-reason counts, and `no_sections_files`. When the index
predates the contract the block is omitted entirely; empty coverage means
unknown, never fabricated. `ok`/`low_confidence` verdicts stay lean.
`build_verdict` also gains a `scorer` integer version pin (starts at 1)
so a stated confidence ties to the scorer that produced it.

Suite parity with jCodeMunch v1.108.145; clean-room jDoc shape (sections,
not symbols). Additive, 1.x-compatible: new persisted field, new response
keys on negative verdicts only. Tests: `tests/test_v1_103_0.py` (9).

## [1.102.0] - 2026-07-18 - reuse an established corpus index across linked Git worktrees (#83)

Item B of the #80 identity meta-issue, PRD by @rknighton. The same
documentation corpus checked out in two linked Git worktrees used to
produce two duplicate physical indexes and a not-found resolution from the
second worktree. One side-effect-free resolver, shared by both public
tools, now translates identity across worktrees: logical identity =
linked-worktree lineage (Git common directory, never inferred from remote
URL, commit, folder name, or content) + repository-relative corpus
location + the Item A durable selection. doc_resolve_repo additively
returns established handles as bounded canonical_candidates with a
worktree_resolution evidence object, read-only, with selection reported
unavailable. index_local reuses a proven-fresh equivalent (same certified
revision, no relevant uncommitted docs) by returning the established
handle with no write; stale, dirty, ambiguous, legacy-unresolved, or
evidence-incomplete outcomes return bounded decisions with no write; new
worktree_mode="branch_local" intentionally creates an exact-path index.
Cross-worktree creation races contend on one lineage-keyed claim with an
under-claim recheck, extending the #82 single-winner rule; the #82
adversarial harness stays 4/4. Additive, 1.x-compatible: optional persisted
identity fields, one new tool parameter, new response objects only.

## [1.101.0] - 2026-07-18 - Item A hardening: single winner, true ambiguity, order-independent identity (#82)

Adversarial QA by @rknighton reproduced four gaps in the 1.100.0 corpus
identity guarantees; all four are closed, verified by his supplied harness
(4/4). Creation claims now publish their ownership payload atomically (a
private temp file hardlinked into place), and a claim that exists without a
readable payload blocks creation with a new corpus_creation_in_progress
error instead of racing to a second physical index. Several equivalent
matches now always return bounded ambiguity with no established handle;
registry order never promotes a winner. Durable-selection identity is a
symmetric relation independent of creation order: an intentional named
subset and a full index are distinct corpora in either order, while a
temporary paths refresh remains a directional refresh rule only. Corpus-
shaping inputs (extra_ignore_patterns, follow_symlinks) are folded into the
durable-selection descriptor, and a refresh that changes coverage updates
identity and discloses it via corpus_selection_changed rather than
retargeting silently. Additive, 1.x-compatible.

## [1.100.0] - 2026-07-18 - corpus identity: index_local won't duplicate an equivalent source (#81)

Item A of the #80 identity meta-issue, spec by @rknighton. index_local now
resolves a structured corpus identity before choosing physical storage: the
normalized local root (the same resolve+normcase comparison doc_resolve_repo
uses) plus a durable documentation selection ("full", or a subset descriptor;
paths=["."] counts as full), persisted as DocIndex.corpus_selection. An
equivalent source with no conflicting explicit name reuses the established
handle; an explicit different name returns a corpus_already_indexed conflict
with no persistent write; several equivalent legacy indexes return bounded
ambiguity instead of guessing. A subset paths refresh never redefines the
durable selection, containment alone never establishes identity, and creation
sits behind an atomic claim so overlapping creations converge on one physical
index. Additive, 1.x-compatible, INDEX_VERSION unchanged.

## [1.99.0] - 2026-07-18 - doc_resolve_repo: path to doc-index handle lookup (#79)

Requested by @rknighton. New read-only doc_resolve_repo(path) answers "which
doc index covers this path?" via stored source_root metadata in an O(1)-sized
response: exact root match first, then the most specific containing root;
equally-specific duplicates return bounded ambiguity instead of guessing;
GitHub corpora (no source_root) never match. Suite parity with jCodeMunch's
resolve_repo; the doc_ prefix keeps the two servers collision-free. Tool
count 62 to 63. Additive, 1.x-compatible.

## [1.98.0] - 2026-07-16 - `watch` daemon: keep doc indexes fresh on any on-disk change (#78)

Reported by @oderwat. jDocMunch's index freshness rode entirely on the
PostToolUse hook, which only fires when the *agent* edits a doc file. Docs
changed outside the agent (a git pull, an editor, a build step, a teammate) went
stale until the agent happened to touch that file again. jCodeMunch has had a
`watch-all` daemon for this; jDocMunch now gets the equivalent, scoped to
documentation file types.

New foreground daemon `jdocmunch-mcp watch`: auto-discovers every locally-indexed
doc repo (registry-driven, via `list_repos`), watches each `source_root` with
`watchfiles`, filters to documentation extensions (`.md`/`.rst`/`.txt`/`.adoc`/
`.ipynb`/`.html`/... — the same `_DOC_EXTENSIONS` set the reindex hook uses), and
on any change re-indexes the owning index **incrementally** through the existing
`index_local(paths=[...])` subset path (jdoc#31 semantics: adds/updates listed
files, deletes a listed-but-missing file, never prunes unlisted docs). Repos
indexed while it runs are picked up on the next discovery pass; GitHub-sourced
indexes (no local source_root) are skipped. Clean SIGINT/SIGTERM shutdown; WSL
polling awareness (`JDOCMUNCH_WATCH_POLL_DELAY_MS`, mirrors jcm #356).

Background login service, same as jCodeMunch's: `jdocmunch-mcp watch-install`
registers the daemon as a per-user systemd unit / launchd LaunchAgent / Task
Scheduler task (`jdocmunch-watch`); `watch-uninstall` removes it; `watch-status`
prints service state + per-repo watch coverage. The daemon launches via
`sys.executable -m jdocmunch_mcp watch`, so a `__main__.py` entry point was added.

New agent-facing MCP tool `get_watch_status` (standard tier, read-only): reports
whether the login service is active and, per local doc repo, whether its
source_root still exists on disk (watchable). Tool count 61 -> 62.

New dependency `watchfiles>=0.21.0` (the only new runtime dep; the daemon fails
with a clear message if it's somehow absent).

**Disclosure:** README gains a "Background behavior, fully disclosed" section
(the file watcher, the opt-in login service, the existing hooks, telemetry, and
the local store) and drops "real-time file watching" from "Not intended for."
Additive, 1.x-compatible: no tool rename/removal, no `INDEX_VERSION` bump, no
wire change to existing tools. Tests: `tests/test_v1_98_0.py` (15) +
`tests/test_server.py` count/name updates.

### Added
- `jdocmunch-mcp watch` foreground daemon (`src/jdocmunch_mcp/watch.py`).
- `jdocmunch-mcp watch-install` / `watch-uninstall` / `watch-status` login-service
  commands (`src/jdocmunch_mcp/service_installer.py`).
- `get_watch_status` MCP tool (`src/jdocmunch_mcp/tools/get_watch_status.py`).
- `src/jdocmunch_mcp/__main__.py` so `python -m jdocmunch_mcp` works.
- `watchfiles>=0.21.0` runtime dependency; `JDOCMUNCH_WATCH_POLL_DELAY_MS` env var.

## [1.97.1] - 2026-07-16 - docs only

Documentation wording only. No code, wire-format, or behavior change from 1.97.0.

## [1.97.0] - 2026-07-16 - update model price constants to current Anthropic pricing

Updates the model input-price constants used by the `cost_avoided` dollar
estimate to Anthropic's current published rates: Opus $5/MTok, Sonnet $3/MTok,
Haiku $1/MTok. Anthropic has reduced input pricing across the Opus line since
these models launched, so the constants now track current pricing.

Token savings are measured in tokens and valued at the applicable model rate,
so the underlying savings are unchanged; only the price constants now reflect
current pricing.

### Changed
- `claude_opus` input rate set to the current $5/MTok (comment cites the dated
  source, anthropic.com/pricing 2026-06-24).

### Added
- `claude_sonnet` ($3/MTok) and `claude_haiku` ($1/MTok) entries, so
  `cost_avoided` / `total_cost_avoided` show the full current model set (parity
  with the sibling code MCP's price table). Additive keys only; the existing
  `claude_opus` and `gpt5_latest` keys are unchanged in name, so the wire shape
  stays 1.x-compatible.

`cost_avoided` does not touch the public token counter (which stores tokens and
values them at display time). No INDEX_VERSION bump, no tool add/rename. Suite
parity: jcm v1.108.130 (receipt table) + jdata v1.19.0 (same constants).

## [1.95.0] - 2026-07-10 - suite-parity retrieval verdict (`_meta.verdict` on search_sections + find_endpoint)

### Added

- **`search_sections` and `find_endpoint` now emit `_meta.verdict`** — the same
  agent-facing honesty contract the sibling code MCP ships on its search tools. An
  empty or weak result is positive, token-saving evidence: the index can attest
  "this topic is not documented here" instead of leaving the agent to reformulate
  a query for something that provably isn't present. Taxonomy: `ok` /
  `low_confidence` / `absent` / `degraded`.
- **`degraded`** fires when a caller requests semantic search on an index with no
  embeddings — results are lexical-only, so absence is not proven (re-index with
  embeddings for semantic recall). It takes precedence over `absent`.
- **`low_confidence`** keys off the existing retrieval confidence score (the
  documented < 0.4 ambiguity floor), so a returned-but-shaky top hit is flagged.
- **`absent`** carries a `did_you_mean` list of documents whose path or title
  contains a query term, so a miss redirects the agent instead of repeating.
  `find_endpoint` suggests existing endpoint paths that share a segment with a
  missed glob.

Clean-room jDoc implementation (new `retrieval/verdict.py`); only the wire shape
is shared with the sibling MCPs — no cross-suite import. Additive and
1.x-compatible: `_meta.verdict` is a new key, every existing response field is
unchanged, no `INDEX_VERSION` bump, inline compute (no new background or network
behavior). Tests: `tests/test_v1_95_0.py` (13).

## [1.94.0] - 2026-07-08 - large-corpus stability: vectors out of the monolith, throttled reindex hook, cheap list_repos (#75, #76, #77)

Reported by @floke75 (three linked issues, confirmed on two machines; a 16 GB
box suffered cascading jetsam kills / swap storm / WindowServer watchdog restarts
from the interaction of all three). Additive and 1.x-compatible: `INDEX_VERSION`
stays 3, no forced reindex — existing on-disk indexes keep working and drop their
inline vectors on the next save.

### Changed

- **#75 — embedding vectors live only in the sidecar, never inline in the index
  monolith.** `doc_store` persisted every section's vector inline in
  `~/.doc-index/<owner>/<name>.json`, pretty-printed at `indent=2` (~26 KB of JSON
  per 1024-dim section). On a broadly-indexed repo the monolith reached multiple
  GB and every `load_index` parsed the whole thing into Python lists — ~8 GB RSS
  and ~60 s on a 175k-section corpus, and the vectors were already duplicated in
  the `.embeddings.jsonl` cache. Fix: `_index_to_dict` strips the `embedding` key
  non-mutatingly (in-memory sections keep their vectors for the related/
  boilerplate/dedup sidecars built right after `save_index`), the monolith is
  written with compact `separators=(",", ":")` instead of `indent=2`, and vectors
  rehydrate lazily from the sidecar as `array('f')` (~4 KB per section, not ~70 KB
  as float lists) the first time a semantic code path needs them
  (`DocIndex._rehydrate_embeddings`, called from `_ensure_semantic_matrix`,
  `find_similar_sections`, `get_related_sections`, and the `get_doc_health`
  embedding count). `_has_embeddings` treats a present sidecar as "embeddings
  exist". A save-time safety net writes the sidecar first when sections carry
  vectors but none exists yet, so the strip is always lossless. `load_index` on a
  corpus this size drops from ~60 s / ~8 GB to sub-second / <0.5 GB with unchanged
  ranking (float32 shifts cosine ~1e-7, ordering unaffected outside exact ties).

- **#77 — `list_repos` no longer json-parses every monolith to take two
  `len()`s.** `DocStore.list_repos` (the documented first call of a session, also
  hit by the PreCompact snapshot hook) loaded every index monolith just to read
  `repo`/`indexed_at`/`doc_types` and `len(sections)`/`len(doc_paths)`. Each save
  now writes a tiny `<name>.summary.json` sidecar (atomically, inside the same
  per-repo write lock as the monolith), and `list_repos` reads it instead —
  falling back to the full parse for legacy indexes that predate the sidecar, and
  robust against a single corrupt monolith taking the whole listing down.
  `delete_index` removes the sidecar.

- **#76 — the PostToolUse auto-reindex hook is throttled.** `run_posttooluse`
  spawned one fire-and-forget `index-file` per Edit/Write with no lock, debounce,
  or spawn cap, so a burst of N edits fanned out into N concurrent full-index
  loads (the memory amplifier behind the crash). Now: a per-file leading-edge
  **debounce** (`JDOCMUNCH_HOOK_DEBOUNCE_SECONDS`, default 3 s) coalesces rapid
  repeat edits before anything spawns; the hook spawns a new throttled
  `hook-reindex` worker that acquires one of N cross-process **slot locks**
  (`JDOCMUNCH_HOOK_MAX_REINDEX`, default 2) *before* it loads the index and exits
  if the cap is saturated (the next edit reindexes — correctness holds); and an
  opt-in **breadcrumb log** (`JDOCMUNCH_HOOK_LOG=1` → `_hooks/reindex.log`) makes
  pile-ups/skips observable instead of silently discarded to `DEVNULL`. New
  `hook-reindex` CLI subcommand.

Tests: `tests/test_v1_94_0.py` (21); `tests/test_hooks.py` updated for the new
`hook-reindex` spawn target + a debounce-coalesce case.

## [1.93.0] - 2026-07-07 - MCP readOnlyHint annotations (suite parity with jcodemunch PR #361)

### Added

- **Every tool advertises `ToolAnnotations(readOnlyHint=...)`.** MCP clients that
  gate execution (Claude Code plan mode) prompted for approval on every jDoc
  call because tools carried no annotations. Read tools are now
  `readOnlyHint=True` (plan mode runs them silently) and the write-set is
  `False`. Applied at the `list_tools` chokepoint via a non-mutating
  `model_copy`. The write-set (`index_local`, `doc_index_repo`, `delete_index`,
  `define_repo_group`, `tune_weights`, `check_embedding_drift`) is any tool that
  can mutate persistent state under any argument — biased conservative, since
  mislabeling a writer as read-only is the harmful direction. Suite parity with
  jcodemunch-mcp (PR #361) and jdatamunch-mcp. Additive, 1.x-compatible (new
  `tools/list` field only). Tests: `tests/test_v1_93_0.py` (4).

## [1.70.2] - 2026-06-12 - search/verify/event-loop fixes (#32, #33, #34)

Patch release closing the remaining three issues from @mmashwani's
2026-06-11/12 report batch (the first, #31, shipped in v1.70.1).

**#32 - `search_sections` `path_glob` now pre-filters candidates.**
The glob was a tool-layer post-filter applied AFTER the index-layer top-k
cut (only `role` triggered candidate over-fetch), so a glob naming a single
document returned 0 results with confidence 0.0 whenever that document
didn't rank in the corpus-wide top k - near-certain on large corpora.
`DocStore.search` gains a `path_glob` parameter applied as a candidate
pre-filter in all three modes (lexical, semantic, hybrid) alongside the
existing `doc_path` equality check, via a shared `_path_excluded` helper;
the tool-layer post-filter is removed. Ranking now happens within the
glob-matched set, as documented.

**#33 - `verify_index` accounts for unverifiable sections.**
Sections persisted with an empty byte range (`byte_end <= byte_start`) were
skipped with a bare `continue`, so the failure counters didn't sum to
`section_count` and hundreds of unverifiable sections (e.g. every section
from the structured OpenAPI parser) read as a fully clean index. New
`skipped_count` and `skipped_sections` (reason `"empty_byte_range"`) close
the arithmetic; the invariant `clean + drift + missing + error + skipped ==
section_count` is now tested. The docstring's stale promise to route these
into `missing_sections` is corrected: unverifiable-by-design is a distinct
signal from corruption.

**#34 - `index_local` no longer blocks the MCP event loop.**
The full index + embed pipeline ran synchronously inside the async
`call_tool` handler, monopolizing the server's single asyncio loop past
client tool timeouts; once the client timed out, every subsequent call also
timed out while the server kept working. `index_local` now dispatches via
`asyncio.to_thread`, so cheap tools (`doc_list_repos`, `search_sections`)
stay responsive during long indexing runs. The v1.69.2 cross-process
index-write lock already serializes concurrent same-repo writes. The
larger suggestions from #34 (background job + progress polling, vectorized
cosine scoring) are acknowledged and deliberately deferred.

Additive per the 1.x contract: new defaulted kwarg on `DocStore.search`,
new response keys on `verify_index`, no tool or wire-shape removals.
Regression tests in `tests/test_v1_70_2.py`.

## [1.70.1] - 2026-06-12 - `paths` subset refresh no longer prunes the rest of the index (#31)

Patch release. Fixes a data-loss bug reported by @mmashwani in #31:
`index_local(paths=[...])` (and CLI `index-local --paths-from FILE`) on an
existing incremental index treated every indexed file NOT in the list as
deleted. A refresh of 1-3 changed files collapsed a whole corpus — e.g.
176 files / ~2957 sections reduced to the listed file's 11 sections —
directly contradicting the documented intent of `paths` ("batch-indexing
exactly the files an agent already knows about").

Root cause: `paths` only narrowed which files were read into
`current_files`; `DocStore.detect_changes` then computed deletions as
`old_set - new_set` against the full existing index, so every unlisted
file was pruned by `incremental_save`.

Fix, in `tools/index_local.py`: when `paths` is provided on the
incremental path, the deletion diff is scoped to the requested subset.
Listed files are added/updated; a listed file that no longer exists on
disk is removed; files under a listed directory are diffed against that
subtree; indexed files outside the listed subset are never touched.
Listing the corpus root (`.`) keeps the full-corpus diff, and the
walk-based (no-`paths`) path is unchanged. A subset refresh can now also
process pure deletions (every listed file gone from disk) instead of
failing with "No documentation files found"; that error still applies
when there is no existing index to update.

Additive per the 1.x contract: no tool/response shape changes; the only
behavioral change removes an undocumented destructive side effect.
Regression tests in `tests/test_v1_70_1.py`.

## [1.70.0] - 2026-06-11 - recency window on weight tuning

`tune_weights` now learns from a recency window of the ranking ledger
instead of the lifetime history. New `max_age_days` parameter (default 90;
`0` restores the lifetime read) on the MCP tool, `tune_one_repo`, and
`tune_all_repos`; `ranking_db_query` gains a `window_seconds` filter to
support it.

Previously every ranking event ever recorded for a repo fed the
`semantic_weight` proposal, so as a doc corpus and its query patterns
drifted, stale events kept anchoring the learned weight to a distribution
that no longer exists. Recent research on memory systems documents exactly
this failure mode: accumulated context that can't distinguish current from
stale signal degrades retrieval quality over time. Mirrors jcodemunch-mcp
v1.108.53.

Additive per the 1.x contract: new defaulted kwargs and new response keys
(`max_age_days` on tuner results) only; existing call shapes keep working.

## [1.69.2] - 2026-06-10 - serialize concurrent same-repo index writes (PR #28)

Patch release. Fixes a data race when two processes write the same repo's
index at once (e.g. a scheduled reindex and a per-edit hook). Originally
contributed by @Chrisr6records; the cross-platform lock and the Windows
replace-retry were added here to carry it across the finish line.

jdocmunch rewrites the whole `<name>.json` on every save. The two writers
both wrote a shared deterministic `<name>.json.tmp` and then `os.replace`-d
it into place with no lock, so concurrent writers could install corrupt or
partial JSON (the repo then reads as both "corrupt" and "absent") or silently
lose an update (last-replace-wins on the read-modify-write in
`incremental_save`).

Fix, in `storage/doc_store.py`:
- **Per-PID temp name** (`<name>.json.<pid>.tmp`) so concurrent writers never
  share, and clobber, one temp file.
- **Cross-process write lock** around `save_index` / `incremental_save` (the
  whole read-modify-write), backed by `flock` on POSIX and `msvcrt.locking`
  on Windows, on a per-repo `<name>.json.lock`. This is what closes the
  lost-update window, on both platforms.
- **Bounded replace-retry** (`_atomic_replace`): on Windows a concurrent
  reader holding the destination open makes `os.replace` raise
  `PermissionError` (WinError 5/32) transiently; a brief backoff rides it out,
  then re-raises the original error if it never clears. POSIX `rename` is
  atomic and never hits this.
- `delete_index` cleans up the per-repo `.lock` file.

The PR's original lock was POSIX-only (`fcntl`), which no-op'd on Windows and
left both the lost-update race and the `os.replace` `WinError 5` unfixed
there; both are now covered. Fully additive: no `INDEX_VERSION` change, no
tool/response change, and the default failure mode is unchanged (the retry
never introduces a new raise -- 1.x contract). New regression tests in
`tests/test_concurrent_index_writes.py` reproduce both races across real
processes and pass on Windows and POSIX.

## [1.69.1] - 2026-06-10 - redirect git subprocess stdin to DEVNULL (PR #30)

Patch release. Fixes a Windows-only deadlock that wedged the MCP stdio
server permanently on any `index_local` call. Contributed by @Derjyn.

`_git` and `_git_bytes` spawned git with `stdout=PIPE, stderr=DEVNULL`
but left `stdin` un-redirected. Under the MCP stdio transport the git
child inherited the server's stdin, which is the JSON-RPC pipe from the
client; Git for Windows blocked on that inherited handle and never
exited. The `JDOCMUNCH_GIT_TIMEOUT` guard couldn't recover: the timeout
killed the direct child, but the post-kill `communicate()` drain then
blocked forever joining the reader thread because the `cmd\git.exe`
wrapper chain still held the inherited pipe handles. The event loop
wedged inside the synchronous tool call.

The CLI `index-local` path never hung because its stdin is a console
handle, not a pipe, which made the bug look transport-specific. Both git
and non-git target folders hung (a non-git folder still calls
`local_git_head` -> `git rev-parse --is-inside-work-tree`).

Fix: pass `stdin=subprocess.DEVNULL` in both helpers. Pure no-op for
behavior; none of the spawned git commands (`rev-parse`,
`status --porcelain`, `ls-files`) read stdin. With the patch the same
stdio harness calls complete in 0.1-0.6s.

## [1.66.3] - 2026-05-16 - openai-compatible: probe actual dim at init (jdoc#20)

Patch release. Hardens the openai-compatible provider added in v1.66.0.

## The silent-corruption window

`_OpenAICompatibleProvider` returned `(f"{url}::{model}", None)` from
`_provider_identity()` because the embedding dim was unknown without
calling the endpoint. The on-disk cache (`embeddings/cache.py`) handles
`dim=None` by relaxing the strict dim check to a wildcard.

That composes correctly when the backing model stays put. But if a user
keeps the URL/model env vars constant and swaps the backing model behind
the endpoint -- a realistic Ollama scenario, retagging
`nomic-embed-text` to point at `all-minilm` -- the cache identity still
matches, and old 768-dim vectors get mixed with fresh 384-dim vectors.
Downstream cosine math either crashes on shape mismatch or silently
returns garbage similarity scores.

## The fix

`_OpenAICompatibleProvider.__init__` now embeds a one-token canary at
construction time to discover the endpoint's actual embedding dim, and
stores it on `self.dim`. `_provider_identity("openai-compatible")` reads
that dim out of the cached provider singleton. The cache layer's strict
dim check now engages and a silent backing-model swap forces a clean
re-embed.

Probe failure is non-fatal: `self.dim` stays `None`, the cache layer
falls back to its wildcard-dim behavior (v1.66.0 semantics). Network
outage, misbehaved endpoint, or any other probe error degrades
gracefully.

Cost: one extra round-trip on provider init (per process), once per
session. Cheap.

## Tests

3 new regression tests in `tests/test_openai_compatible_embeddings.py`:
probe-discovers-actual-dim, probe-failure-sets-dim-none, and
identity-uses-probed-dim-when-instance-cached. The four existing tests
that assert on the fake client's `.calls` list were updated to account
for the probe as the first recorded call (skipping `calls[0]` or
asserting the probe explicitly).

Full suite: 1254 passing.

## Cross-suite

When jcm and jdata pick up the openai-compatible provider (jcm#302,
jdata#2), the same probe-at-init pattern should ship in those ports.

## [1.66.2] - 2026-05-16 - warm sentence-transformers before stdio (jdoc#19)

Patch release. Reported by @rknighton on jdoc#19.

The first semantic `search_sections` call hung when sentence-transformers
was the configured provider. The model lazy-loads on first `embed_query`,
and that load (a) can exceed the MCP client's tool-call timeout and
(b) writes progress/download chatter to stdout, corrupting MCP JSON-RPC
framing. Same call worked from a direct Python entry point because
nothing was contending for stdout.

Fix: warm the active embedding provider in `run_server()` before
entering `stdio_server()`. `provider.warmup()` is gated on provider
type -- only sentence-transformers gets warmed (it's the only one
with significant cold-start latency and stdout-leak risk); network
providers (gemini, openai, openai-compatible) are skipped to avoid
an avoidable startup round-trip. The warmup runs inside a
`contextlib.redirect_stdout(sys.stderr)` so any noisy library writes
land somewhere safe.

Warmup failure is non-fatal: server still starts, the first real
embed call retries cleanly.

Regression coverage in `tests/test_hybrid_search.py` (4 new tests):
network providers skip warmup, unconfigured provider skips warmup,
sentence-transformers gets warmed, exception during warmup is
swallowed. Full suite: 1251 passing.

## [1.66.1] - 2026-05-16 - `should_embed("false")` now parses as False (jdoc#18)

Patch release. Reported by @rknighton on jdoc#18.

`should_embed(flag)` resolved any non-empty string via `bool(flag)`, so
`use_embeddings="false"` evaluated to `True` and silently turned
embeddings on. MCP tool inputs that arrive over the wire as JSON strings
(`"false"`, `"0"`, `"no"`) all hit this path.

Fix: recognise common string booleans (case-insensitive, whitespace-
trimmed) before the `bool()` fallback. Recognised truthy: `"true"`,
`"1"`, `"yes"`, `"on"`, `"t"`, `"y"`. Recognised falsy: `"false"`,
`"0"`, `"no"`, `"off"`, `"f"`, `"n"`, `""`. `"auto"` behavior preserved.

Unknown strings still fall through to `bool(flag)` to preserve 1.x
compatibility: a typo like `"flase"` remains truthy as it did before,
rather than silently disabling embeddings. The contract is "we
recognise the obvious cases; we don't change behavior for inputs we
don't recognise."

Regression coverage in `tests/test_hybrid_search.py` (3 new tests, 19
total in that file). Full suite: 1247 passing.

## [1.66.0] - 2026-05-16 - openai-compatible embeddings (PR #17)

Adds opt-in `openai-compatible` embedding provider for any
OpenAI-API-shaped endpoint (Ollama, vLLM, LiteLLM, llama.cpp,
LM Studio, etc.). Contributed by @DevItBetter via PR #17.

Four new env vars, all opt-in, no default-behavior change:

- `JDOCMUNCH_EMBEDDING_PROVIDER=openai-compatible` (required to activate)
- `JDOCMUNCH_OPENAI_COMPAT_URL` (required when active)
- `JDOCMUNCH_OPENAI_COMPAT_MODEL` (required when active)
- `JDOCMUNCH_OPENAI_COMPAT_API_KEY` (optional, defaults to literal
  `"local"`; never falls back to `OPENAI_API_KEY`)
- `JDOCMUNCH_OPENAI_COMPAT_BATCH_SIZE` (optional, default 32)

Design highlights worth preserving:

1. **Explicit-only activation.** Never auto-detected. Setting only the
   URL/model without the provider env var returns `None` from
   `get_provider_name()`.
2. **Credential isolation.** Default API key is the literal `"local"`,
   never falls through to `OPENAI_API_KEY`. Closes the bug class where
   a real OpenAI key could leak to a localhost endpoint.
3. **Cache signature** includes URL, model, first-8 of compat key, and
   batch size. Ambient `OPENAI_API_KEY` is excluded.
4. **Provider identity** returns `(f"{url}::{model}", None)`; cache
   layer relaxes the dim check when dim is unknown.

Test coverage in `tests/test_openai_compatible_embeddings.py` (16 tests,
304 lines): provider selection, missing-config handling,
non-auto-detection, credential isolation, batch-size defaults +
overrides + invalid fallback, signature variance, identity, and both
query-cache and section-cache invalidation on model change.

Follow-ups filed: jdoc#20 (pin actual dim via canary at provider init
to close a silent backing-model-swap corruption window),
jcm#302 + jdata#2 (sibling-parity ports).

## [1.65.0] - 2026-05-14 - prefer-newest walk order on truncation (jdoc#16)

Follow-up to jdoc#15 (@LuigiNicaPRO). When the corpus exceeds `max_files`
and truncation kicks in, the previous walker took the first `max_files`
in filesystem-walk order -- non-deterministic from the user's
perspective. A file edited 4 minutes before the index call could be
silently dropped while older files made the cut. Reported by
@LuigiNicaPRO as suggestion #4 on jdoc#15; deferred to its own ship.

New `sort_by` kwarg on `index_local` and `discover_doc_files`:

- `sort_by="newest"` **(new default):** when `discovered > max_files`,
  sorts by mtime descending so the indexed subset is always the N
  most recently-edited files. Recent edits are always in the index
  regardless of filesystem-walk position.
- `sort_by="walk_order"`: pre-1.65 behavior. Useful for deterministic
  reproducible builds where mtimes shift but content doesn't.

The sort only runs on the truncation path (`discovered > max_files`),
so corpora under the cap pay zero cost. mtime is captured in the same
`stat()` call that already does the size check, so no extra syscalls
either.

Regression coverage in `tests/test_index_local_sort_by.py` (6 tests).

## [1.64.2] - 2026-05-14 - silent truncation footgun in `index_local` (jdoc#15)

Reported by @LuigiNicaPRO: `index_local()` on a 5,705-file Obsidian Vault
returned `success: true` and `file_count: 498` with no programmatic
signal that ~90% of the corpus had been silently dropped. Default
`max_files=500` was buried in the schema; the cap-hit hint was a
free-text `note` string in the response.

Four fixes:

1. **Default `max_files` raised from 500 to 10,000.** Modern doc repos
   and Obsidian Vaults routinely exceed 500.
2. **Walker counts past the cap** (up to a 20x safety ceiling) so
   `discovered` reflects the true corpus size, not the cap. Returns a
   new tuple shape `(files, warnings, discovered_count)`.
3. **Structured top-level truncation fields**: when the cap is hit, the
   response now includes `truncated: true`, `discovered: <total>`,
   `indexed: <max_files>`. Programmatic detection is trivial:
   `if result.get("truncated"):`. When the corpus fits, `truncated:
   false` is set explicitly.
4. **Structured warning entry** in the existing `warnings` array
   alongside the legacy `note` string (kept for back-compat).

Both the full-index and incremental code paths surface the new fields.

Walker order is still filesystem order -- prefer-newest is a useful
future enhancement (@LuigiNicaPRO's suggestion #4) but lands cleanest
in a separate ship since it changes which subset gets indexed, not
just how truncation is reported.

Regression coverage in `tests/test_index_local_truncation.py` (6 tests).

## [1.64.1] - 2026-05-14 - O(N^2) hang in `related_persist.build()` (jdoc#14)

Reported by @LuigiNicaPRO with a py-spy backtrace and a working local
patch in hand: `index_local` on a 10-20k-section repo hung at 100% CPU
on a single thread. The docstring claimed `build()` was O(N) on
structural edges; it was actually O(N^2) on two stacked patterns:

1. `section_dicts` was rebuilt inside the per-section loop on every
   iteration -- O(N) work x N iterations = O(N^2) before any neighbor
   computation began.
2. `structural_neighbors()` rebuilt its by-id map and called
   `_children_of(parent_id, sections)` up to 4 times per section, each
   a linear scan -- another O(N) per outer iteration.

Fix: precompute `section_dicts`, the by-id map, and a new
parent->children map once before the loop and thread them into the
per-section calls via two new optional kwargs on `structural_neighbors`
and `semantic_neighbors`. External callers ignore the new kwargs and
keep the original behavior bit-for-bit -- the cache parameters are
prefixed `_` to mark them as internal hot-path use only.

Bench (Windows / Python 3.14): the fixed path indexes 10k sections in
~0.6s. The pre-fix path on the same input ran for minutes before being
killed.

Regression coverage in `tests/test_related_persist_perf.py`: asserts
the build scales linearly between 2k and 4k sections (ratio <3.5x) and
that 15k completes in <5s.

## [1.64.0] - 2026-05-14 - `tool_profile` + `disabled_tools` config (#297)

Reported by @AlexJ-StL in #297: Google Antigravity caps MCP-server tool
counts at 50, but jdocmunch shipped 60 tools with no way to trim them
short of disabling the whole server. Sibling-parity gap with jcm, which
has had `tool_profile` and `disabled_tools` since v1.78.

Two new env-var-driven knobs in `server.py`:

- `JDOCMUNCH_TOOL_PROFILE=core|standard|full` (default `full`).
  - `core` (13 tools): index + the navigation/search essentials.
  - `standard` (~50 tools): core + analysis/cross-reference tools.
  - `full` (60 tools): everything, current behavior.
- `JDOCMUNCH_DISABLED_TOOLS=tool1,tool2,...` removes named tools from
  both the listed schema and the call dispatcher. Composes with
  `tool_profile`.

Filtering is enforced in `list_tools()` (schema visibility) AND
`call_tool()` (call-time rejection) so a client that cached the schema
gets a clear error if it invokes a disabled tool. `jdocmunch_guide`
survives tier filtering (so a one-line CLAUDE.md keeps working at any
tier) but honors `disabled_tools` (it's documentation, not a control
surface) -- mirrors jcm v1.108.8's issue-#298 resolution.

Antigravity users with the full munch suite can now run:

```jsonc
// per-server env vars
"jdocmunch": { "env": { "JDOCMUNCH_TOOL_PROFILE": "core" } }
```

to fit under the 50-tool cap.

## [1.63.3] - 2026-05-13 - `jdocmunch_guide` sibling-parity tool

Adds `jdocmunch_guide` -- the doc-MCP sibling of `jcodemunch_guide` (jcm
since v1.84.0). Returns the version-current CLAUDE.md / AGENT.md policy
snippet for jdocmunch-mcp so an agent can keep a one-line CLAUDE.md
(`"Call jdocmunch_guide and strictly follow its instructions."`) instead
of pasting a static block that drifts from the installed version.

Backstory: GitHub issue #296 (Codex Desktop compatibility report by
@rknighton) noted that jcodemunch-mcp ships a guide tool but jdocmunch-mcp
doesn't, leaving agents told to call `<pkg>_guide first` without an
onboarding entry point for the doc surface. Sibling parity closes the
gap. Companion v1.12.2 release of jdatamunch-mcp ships `jdatamunch_guide`
on the same shape.

Tool count 59 -> 60. No tool, schema, or wire-format change for existing
tools. 1205 tests pass (1199 + 6 new in `test_v1_63_3.py`).

## [1.63.2] - 2026-05-12 - drift-proof __version__ via importlib.metadata

`src/jdocmunch_mcp/__init__.py` now derives `__version__` from
`importlib.metadata.version("jdocmunch-mcp")` instead of a hardcoded
literal. Reads the wheel's metadata at import time, so pyproject.toml
and the runtime version string can no longer disagree by construction.

Backstory: v1.63.0 shipped with the hardcoded `__version__` stuck at
1.60.0 (three minors stale) because nothing cross-checked it against
pyproject. v1.63.1 added a `tests/test_version_sync.py` regex guard,
but jcodemunch-mcp already had a better pattern. This release ports
that pattern over and retires the test (no longer reachable code).

When run from a source checkout without pip install, `__version__`
resolves to `"unknown"`. The replay-runner's `_resolve_version()`
already falls back to parsing `pyproject.toml` in that case, so
baseline-result filenames stay correct on source builds.

No tool, schema, or wire-format changes.

## [1.63.1] - 2026-05-12 - CI green: fixture query rename + full-history checkout

Patch release that turns master green again. Two independent CI fixes,
no behavior change for installed users.

1. Replay fixture: the `wiki stats` query in `self_v1_11_0.json` collided
   with the `### Stats` H3 subheadings that v1.62.0 and v1.63.0 hand-added
   to CHANGELOG.md. BM25 ranked those short, dense sections above the
   target wiki-benchmark page, dropping MRR from 1.0 to 0.925 (over the
   0.06 gate). Renamed to `wiki benchmark`. Expected target returns to
   rank 1 with a clean margin and the slug `jdocmunch-mcp-wiki-benchmark`
   is the unambiguous lexical anchor for it.
2. Workflow checkout: both `test.yml` and `replay.yml` now set
   `fetch-depth: 0` on `actions/checkout@v5`. The shallow default broke
   `tests/test_v1_35_0.py::TestChangelogGenerator::test_runs_against_real_repo`
   on any push whose HEAD wasn't itself a `release:` commit, because
   `scripts/generate_changelog.py` walks `git log` for release subjects
   and a depth-1 clone had none to match.

No tool, schema, or wire-format changes. v1.63.1 baseline result captured
at `benchmarks/replay/results/self_v1_11_0-v1.63.1.json` (1.0 / 1.0 / 1.0).

## [1.63.0] — 2026-05-12 — `get_doc_pr_risk_profile` (Phase-2 sibling-parity COMPLETE)

Composite doc-PR risk profile. Fuses five orthogonal signals over a
caller-supplied list of changed sections into a 0-1 `risk_score` with
overall `risk_level` (low / medium / high / critical), a ranked top-5
list of blockers, and a one-line `recommended_action`. Mirrors jcm's
`get_pr_risk_profile`.

### Signals

| Signal                | Source                                              |
|-----------------------|-----------------------------------------------------|
| `volume`              | changed sections / total sections (×10 cap)         |
| `blast_radius`        | mean blast_score for modified + deleted sections    |
| `backlink_burden`     | avg inbound references per changed section / 5     |
| `tutorial_disruption` | % of changes on tutorial chains                     |
| `role_weight`         | % of changes hitting tutorial/reference/guide roles |

Weights: `volume 0.15 + blast 0.30 + backlinks 0.20 + tutorial 0.20 + role 0.15`.
Thresholds: `≤0.25 low / ≤0.50 medium / ≤0.75 high / >0.75 critical`.

### Input shape

Caller passes `changed_sections` as either bare section IDs (str,
defaults to `kind=modified`) or `{section_id, kind}` dicts where
`kind ∈ {added, modified, deleted}`. Added sections skip backlink
lookup since they cannot have inbound refs yet.

The tool does **not** diff anything itself — pair with `get_recent_changes`
or compute the list from `git diff` in your CI step.

### Stats

- Tool count: 59 (+ `get_doc_pr_risk_profile`)
- Tests: 1196 passed (+12 new — 5 pure-function + 7 integration)

This completes Phase 2 of the sibling-parity PRD across all three munches.

---

## [1.62.0] — 2026-05-12 — `doc_health_radar` + `diff_doc_health_radar`

Six-axis health radar for documentation indexes, plus a pure-function
diff helper. Third leg of the suite-wide radar pattern (jcm's
`health_radar.py` + jData's `data_health_radar`).

### Axes

Each axis scores 0-100 (higher = healthier):

| Axis                | Source                                              |
|---------------------|-----------------------------------------------------|
| `freshness`           | fresh / (fresh + edited + stale) × 100            |
| `link_integrity`      | linear penalty per broken link (relative to sections) |
| `orphan_health`       | linear penalty per orphan section                 |
| `embedding_coverage`  | embedded sections / total sections × 100          |
| `role_coverage`       | sections with non-unknown role / total × 100      |
| `drift_health`        | canary clean → 100; alarm → 0; no canary → omitted|

`freshness` is omitted when section_count is zero. `drift_health` is
omitted when no embedding-drift canary has been captured. Omitted axes
appear in `omitted_axes` and never silently penalise the composite —
radars stay comparable across repos with different setup states.

### `diff_doc_health_radar`

Pure function: takes two radar payloads, returns per-axis deltas,
composite delta, grade change, regression + improvement lists at a
3-point threshold, and a one-line verdict. No I/O.

### Stats

- Tool count: 58 (+ `doc_health_radar`, `diff_doc_health_radar`)
- Tests: 1184 passed (+12 new; 12 pre-existing baseline-gate failures unaffected)

---

## [1.61.0] — 2026-05-12

### New: explicit-paths indexing

`index_local` gains a `paths=[...]` parameter that bypasses the directory
walk and indexes only the listed files / subdirs. Each entry can be
absolute or relative to the `path` root. Useful for batch-indexing
exactly the doc files an agent already knows about — e.g. *the docs git
just touched*, *the pages in this PR's diff*, *the markdown matched by
fd / rg* — without the cost (or surprise) of a full-tree walk.

Security: explicit paths are validated the same way as walk-discovered
files — entries outside the root, path-traversal attempts, and symlink
escapes are rejected with per-entry `warnings`. Unsupported extensions
are warned-and-skipped rather than silently passed.

CLI: new `--paths-from FILE` flag on `jdocmunch-mcp index-local`. Use
`-` for stdin to make the command pipe-friendly with `find`, `fd`,
`fzf`, and `rg`:

```bash
git diff --name-only HEAD~5 -- '*.md' \
  | jdocmunch-mcp index-local --path docs/ --paths-from -
```

Empty input is treated as an error so the command doesn't silently fall
through to a full-tree index. Lines beginning with `#` are skipped.

### Notes
- Fully additive — `paths` defaults to `None`, preserving every existing
  call shape. The MCP `index_local` tool's `inputSchema` gains an
  optional `paths: list[string]` field with the same semantics.
- 10 new tests in `test_v1_61_0.py`. 1174 passed.

## [1.60.0] — 2026-05-11

### New: `find_similar_sections` — multi-signal dedup detection

Every wiki of size accumulates "three pages that all say the same
thing." This tool surfaces them. Multi-signal scoring fuses embedding
cosine (when the index has embeddings) with title + body lexical
Jaccard, gated by a cheap title-token pre-filter to keep cost bounded
on large wikis.

Output is cluster-shaped: one entry per group of overlapping sections,
each with a `canonical` (recommended keeper, ranked by backlink_count +
byte_length) and `variants` to fold in. Verdict tiers per cluster:

- `near_duplicate` — combined score ≥ `near_duplicate_threshold` (0.92)
- `overlapping_topic` — combined score ∈ `[min_score, threshold)`
- `parallel_tutorial` — cluster members live in different doc
  directories (suggests parallel guides that should cross-reference
  rather than be merged)

Defaults: `min_score=0.7`, `max_clusters=50`, `max_sections=1000`.
Parser-artifact filter drops zero-byte-range wrapper sections so they
don't cluster with their own heading-level twins.

Read-only. Inspired by `find_similar_symbols` in jcodemunch-mcp (see
`C:/MCPs/PRD_sibling_parity_v1.md` §6.2). **Completes the jDoc Phase-1
batch from the sibling-parity PRD** (joins `check_section_delete_safe`
+ `get_section_blast_radius`).

### New: `get_section_blast_radius` — transitive impact of a section change

Companion to `get_backlinks` (which is depth 1 only). Walks the inbound
reference graph to `max_depth` (default 3) and classifies each hit as
`anchor` (link targets this section's slug), `doc` (link targets the
enclosing doc), or `tutorial` (section appears in a Next/Prev / toctree
chain).

Returns `direct_impact` (depth 1), `transitive_impact` (depth ≥ 2), a
`summary` of counts, and a normalised `blast_score` in [0, 1] so blast
radius is comparable across sections of different size.

Read-only. Inspired by `get_blast_radius` in jcodemunch-mcp (see
`C:/MCPs/PRD_sibling_parity_v1.md` §6.3).

### New: `check_section_delete_safe` — composite deletion preflight

First Phase-1 deliverable from the sibling-parity PRD. Answers the
question every wiki maintainer asks every week: *can I safely remove
this section?*

Fuses four channels into a single verdict plus up to five ranked
blockers and a one-line `recommended_action`:

1. **Tutorial-path membership** — section is part of a Next/Prev chain,
   Sphinx toctree, VuePress sidebar, or ordered-filename sequence. High
   severity — deleting breaks readers walking the chain.
2. **Anchor-specific backlinks** — other sections link to `doc#slug`.
   High severity — those anchored links 404 once the section is gone.
3. **Transitive doc-level backlinks** — BFS over inbound refs to
   `transitive_depth` (default 3). Medium severity above a threshold of
   3 referers.
4. **Recent-edit recency** — section's source touched within
   `recent_edit_days` (default 14), or sits in FreshnessProbe's
   `edited_uncommitted` bucket. Low severity — defer deletion.

Verdict tiers (highest first): `tutorial_path_blocking`,
`anchor_referenced`, `backlinks_blocking`, `recently_edited_blocking`,
`safe_to_delete`.

Read-only. Composes existing primitives (`get_tutorial_path`,
`get_backlinks`, `FreshnessProbe`) — no new persisted state, no
INDEX_VERSION bump.

Inspired by `check_delete_safe` in jcodemunch-mcp (see
`C:/MCPs/PRD_sibling_parity_v1.md` §6.1).

## [1.9.0] — 2026-04-19

### New: Hybrid BM25 + semantic search

- **`search_sections` now fuses lexical and semantic scores** when the index has embeddings. New parameters match jcodemunch-mcp's shape:
  - `semantic` — `null`/omit (auto — hybrid when embeddings exist), `true` (force hybrid), `false` (force lexical-only)
  - `semantic_only` — skip lexical entirely, rank purely by embedding cosine
  - `semantic_weight` — 0.0–1.0 weight of the semantic channel in fusion (default 0.5)
- Each channel min-max-normalized to [0,1] within the candidate set, then weighted sum. When `embed_query` returns `None` (provider disabled at query time), hybrid gracefully degrades to lexical. Zero performance impact when the index has no embeddings.
- `_meta.search_mode` now reports one of `hybrid`, `semantic_only`, or `lexical` (replacing the previous binary `semantic`/`lexical`). `_meta.semantic_weight` is surfaced on hybrid calls.

### New: `use_embeddings="auto"` default

- `index_local` and `doc_index_repo` now default `use_embeddings` to `"auto"` — embeddings are generated automatically whenever an embedding provider is configured (`GOOGLE_API_KEY`, `OPENAI_API_KEY`, or sentence-transformers installed). Explicit `true`/`false` still honored.
- `index-file` now preserves embedding parity: when re-indexing a single file into an index that already has embeddings, the new sections get embedded too (previously left empty).

### Tests

- 16 new tests covering `should_embed` flag resolution, hybrid fusion ranking, `semantic=False` short-circuit, semantic-only, `semantic_weight=0` reduction to lexical, graceful degradation, and search_mode reporting (400 total).

## [1.8.1] — 2026-04-15

### Documentation
- **Hermes Agent integration** — added "Works with" section to README with Hermes Agent config example; submitted optional skill PR to [NousResearch/hermes-agent#10413](https://github.com/NousResearch/hermes-agent/pull/10413)

## [1.7.1] — 2026-04-09

### New features

- **`meta_fields` support** — control which `_meta` fields appear in tool responses via `JDOCMUNCH_META_FIELDS` env var. Matches jcodemunch-mcp's `meta_fields` affordance. Values: unset/`[]` = strip `_meta` entirely (default, maximum token savings), `null`/`all`/`*` = include all fields, comma-separated list = include only those fields (e.g. `timing_ms,powered_by`).

### Tests

- 11 new tests for meta_fields config parsing and filtering (358 total)

## [1.7.0] — 2026-04-09

### New: Full `init` onboarding

- **`jdocmunch-mcp init`** — One-command setup matching jcodemunch-mcp's UX:
  - Detects installed MCP clients (Claude Code CLI, Claude Desktop, Cursor, Windsurf, Continue)
  - Patches each client's config JSON to add jdocmunch as an MCP server
  - Installs a Doc Exploration Policy into CLAUDE.md (global or project scope)
  - Installs Cursor rules (`.cursor/rules/jdocmunch.mdc`) and Windsurf rules (`.windsurfrules`)
  - Installs enforcement hooks (PreToolUse, PostToolUse, PreCompact)
  - Indexes the current working directory
  - Supports `--dry-run`, `--demo`, `--yes`, `--no-backup`, `--client`, `--claude-md`, `--hooks`, `--index`
  - Interactive prompts for scope selection when run in a terminal

### New: `claude-md` subcommand

- **`jdocmunch-mcp claude-md`** — Print the Doc Exploration Policy to stdout
- **`jdocmunch-mcp claude-md --install global|project`** — Append policy to CLAUDE.md (idempotent)

### New: `index-file` single-file re-index

- **`jdocmunch-mcp index-file <path>`** — Re-index a single doc file within an existing index without re-walking the entire folder. Finds the owning index automatically, re-parses, and updates in place via incremental_save.
- PostToolUse hook now spawns `index-file <path>` instead of `index-local --path <dir>` for faster, more targeted re-indexing after edits.

### Tests

- 20 new tests for client detection, config patching, CLAUDE.md injection, Cursor/Windsurf rules, claude-md command, index-file tool, CLI dispatch (347 total)

## [1.6.0] — 2026-04-09

### New: CLI hook system for Claude Code

- **`hook-pretooluse`** — PreToolUse hook that intercepts `Read` on large doc files (.md, .rst, .adoc, .txt, etc.) and suggests `search_sections` + `get_section` instead. Warns via stderr; allows the read to proceed (Edit workflow requires Read first).
- **`hook-posttooluse`** — PostToolUse hook that auto-reindexes after `Edit`/`Write` on doc files. Spawns `jdocmunch-mcp index-local` as a fire-and-forget background process.
- **`hook-precompact`** — PreCompact hook that generates a session snapshot (indexed repos, doc/section counts) before Claude Code context compaction, injected as `systemMessage`.
- **`index-local --path <dir>`** — CLI equivalent of the MCP `index_local` tool, callable from shell hooks without a live MCP session.
- **`init --hooks`** — One-command installer that merges all three enforcement hooks into `~/.claude/settings.json`. Additive (preserves existing hooks), creates `.bak` backup by default. Supports `--dry-run`.

### Fixed

- Version mismatch between `__init__.py` and `pyproject.toml` — both now track 1.6.0.

### Tests

- 29 new tests for hooks + init (327 total)

Closes [#8](https://github.com/jgravelle/jdocmunch-mcp/issues/8). Thanks @Will-Luck for the detailed feature request.

## [1.5.3] — 2026-04-07

### Changed
- Switch MCP tool responses from pretty-printed JSON to compact JSON — saves 30-40% tokens per response (jcodemunch-mcp#219)

## [1.5.2] — 2026-04-06

### Added
- **`contrib/build-deb.sh`** — Community-contributed Debian/Ubuntu packaging script for Proxmox and other Linux deployments. Includes venv isolation, systemd unit, and streamable HTTP wrapper. Contributed by @Tikilou. Closes #7.

## [1.5.0] — 2026-04-01

### New tools

- **`get_broken_links(repo)`** — scan all indexed doc sections for internal cross-references that no longer resolve. Checks markdown `[text](target)` links, RST `:ref:`/`:doc:` directives, and anchor-only links (`#heading`). External links (http/https/mailto) are skipped. Each broken entry reports `source_file`, `source_section`, `target`, and `reason` (`file_not_found` | `section_not_found` | `anchor_not_found`). Pure index scan — no re-reading source files.
- **`get_doc_coverage(repo, symbol_ids)`** — given a list of jcodemunch symbol IDs, reports which symbols are mentioned in section titles (documented) vs absent (undocumented). Bridges jcodemunch ↔ jdocmunch. `symbol_ids` capped at 200. Output: `{documented, undocumented, coverage_pct}`.

### Tests

- 26 new tests (298 total)

## [1.4.6] — 2026-03-31

### Housekeeping

- Added `LICENSE` file (dual-use: free for non-commercial, paid for commercial)

## [1.4.0] — 2026-03-13

### New features

- **`get_section_context` tool** — returns a target section's full content alongside its ancestor heading chain (root→parent) and immediate child summaries, all under a configurable `max_tokens` budget. Eliminates the need for whole-file reads when a section alone is too thin to answer a question.
- **sentence-transformers embedding backend** — fully offline embeddings via `sentence-transformers` (default model `all-MiniLM-L6-v2`, override with `JDOCMUNCH_ST_MODEL`). Auto-detected as fallback after Gemini/OpenAI. Nothing leaves the machine.
- **tiktoken-aware token counting** — `count_tokens()` in `storage/token_tracker.py` uses `tiktoken` when installed (cl100k_base), falling back to bytes/4 when not present. Opt-in: no new required dependency.
- **`incremental` parameter on `index_local` and `index_repo`** — callers can now pass `incremental: false` to force a full re-index without deleting the existing index first.

### Performance and correctness

- **In-memory index cache** — `load_index()` now caches parsed `DocIndex` objects keyed by path + `mtime_ns`. Zero `json.load()` calls on repeated tool calls against the same unchanged repo.
- **True incremental GitHub indexing** — `index_repo(incremental=True)` now fetches the HEAD commit SHA first and exits immediately (no tree or file fetches) when the SHA matches the stored value. HEAD SHA stored in the index.
- **Hierarchical section IDs** — slugs are now prefixed with the ancestor heading chain (e.g. `installation/prerequisites` instead of bare `prerequisites`). A new heading inserted in one branch no longer renumbers IDs in other branches. `INDEX_VERSION` bumped to `2` — existing indexes are automatically re-indexed on first access.

### Documentation

- SPEC, ARCHITECTURE, USER_GUIDE, and README audited and reconciled against code reality
- `verify` parameter correctly described as cache integrity verification, not live-source drift detection
- Section ID format updated to show hierarchical slug paths
- Embedding environment variables (`OPENAI_API_KEY`, `JDOCMUNCH_EMBEDDING_PROVIDER`, `JDOCMUNCH_ST_MODEL`) documented throughout

### Tests

- 8 new `get_section_context` tests (248 → 256 total)

---

## [1.1.0] — 2026-03-08

- OpenAPI 3.x / Swagger 2.x parser (`parser/openapi_parser.py`)
- `.yaml`, `.yml`, `.json` files content-sniffed: indexed when spec contains `openapi:` or `swagger:` key; skipped otherwise
- Operations grouped by tag → `## Tag` sections; each endpoint becomes a `### METHOD /path` subsection with parameters, request body, and responses rendered
- Schemas / Definitions section appended with property types and required markers
- `pyyaml>=6.0` already a hard dependency (no new deps)
- 25 new tests (176 → 201 total)

---

## [1.0.0] — 2026-03-07

First stable release. API is now frozen under semantic versioning — no breaking
changes without a major version bump.

### Stable feature set

**Document formats** (11 formats, 14 extensions):
- `.md`, `.markdown`, `.mdx` — Markdown (ATX + setext headings, MDX preprocessing)
- `.txt` — plain text paragraph splitting
- `.rst` — RST heading/adornment parser
- `.adoc`, `.asciidoc`, `.asc` — AsciiDoc `=` heading parser
- `.ipynb` — Jupyter notebook JSON → Markdown conversion
- `.html`, `.htm` — HTML → text conversion, chrome stripped
- `.yaml`, `.yml`, `.json` — OpenAPI 3.x / Swagger 2.x specs (content-sniffed)

**Indexing**
- Incremental indexing: hash-based change detection, only changed/new files re-parsed, atomic save
- Full indexing with gitignore-aware file discovery and security filtering

**Retrieval**
- O(1) section lookup via `__post_init__` id→section dict
- Byte-offset content retrieval with SHA-256 content hash verification
- Token savings tracking (raw file size vs. section response size)

**AI summaries**
- Claude Haiku (`ANTHROPIC_API_KEY`) or Gemini Flash (`GOOGLE_API_KEY`) for section summaries
- Graceful fallback to heading text when no AI key is set

**Security**
- Path traversal protection on all file I/O
- Secret file detection (`.env`, `.pem`, credentials, keys)
- Binary file filtering
- Max file size enforcement

**Test coverage**: 201 tests passing.

### Breaking changes from 0.x
None — the index schema and MCP tool interface are unchanged from 0.1.x.

---

## [0.1.5] — 2026-03-07

- OpenAPI/Swagger parser (`parser/openapi_parser.py`)
- `.yaml`, `.yml`, `.json` added to `ALL_EXTENSIONS` with content sniffing
- `pyyaml>=6.0` added as a hard dependency
- 25 new tests (176 → 201)

## [0.1.4] — 2026-03-07

- Incremental indexing for both `index_local` and `index_repo`
- `DocStore.detect_changes()` and `DocStore.incremental_save()`
- O(1) section lookup via `DocIndex.__post_init__`
- `time.time()` → `time.perf_counter()` across all tools
- 7 new incremental indexing tests (169 → 176)

## [0.1.3] — 2026-03-06

- HTML parser (`parser/html_parser.py`): `<h1>`–`<h6>` → Markdown headings, chrome stripped
- Double `load_index()` fix: `_index` parameter on `get_section_content`
- Token savings: `os.path.getsize()` replaces per-section content summing

## [0.1.2] — 2026-03-05

- Jupyter notebook parser (`parser/notebook_parser.py`)
- AsciiDoc parser (`parser/asciidoc_parser.py`)
- RST parser (`parser/rst_parser.py`)
- Plain text paragraph parser (`parser/text_parser.py`)

## [0.1.1] — 2026-03-04

- Markdown parser with ATX + setext heading support
- Section hierarchy wiring (`parser/hierarchy.py`)
- `DocStore` with atomic save, path traversal protection, secret file detection
- MCP tools: `index_local`, `index_repo`, `get_section`, `get_sections`, `get_toc`,
  `get_toc_tree`, `get_document_outline`, `search_sections`, `list_repos`, `delete_index`
