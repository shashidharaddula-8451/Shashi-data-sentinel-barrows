# DataSentinel — Change Log

## Template for each session:
## YYYY-MM-DD — [Session Theme]
## Files changed:
##   filename.py: what changed (surgical description)
## New components added:
## Open items resolved:
## New open items:

---

## 2026-12-08 — Agents per domain: menu, schedules and page redesign

- **Menus follow the switches.** `components/sidebar.py` and `components/navbar_dbc.py` now build the agent groups from a
  list of visible agents. `app.py` rebuilds both menus from `utils/agent_domain_state.visible_agents(scope)` whenever the
  chosen domain or a switch changes. A **Viewing** picker (left menu; top bar in top-menu mode, shown when there are two or
  more domains) scopes the menu to one domain: choose barrows with Reconciliation and KPI off and only Validation and
  Transformation appear. "All domains" shows an agent while it is on for at least one domain (or has tables that belong to
  no domain). The choice is remembered in the browser. Fails open: if the switches cannot be read, every agent shows.
- **Schedules follow the switches.** Each agent runs as one job over all domains, so a single switched-off domain is handled
  inside the run (the notebooks already skip its tables). `sync_job_schedules()` additionally pauses an agent's scheduled
  jobs when it is off for every domain and resumes them when it is switched back on. It only resumes a job it paused itself
  (tag `datasentinel_paused_by_agent_switch`), and skips jobs that do not exist. Job names: `agent1-validation`,
  `agent1-baseline-computation`, `agent2_cross_layer_reconciliation`, `agent3_silver_sql_review`,
  `agent4_gold_kpi_validation`. It runs after Apply and reports what it did. The app's token must be allowed to edit those jobs.
- **Page redesign** (`pages/agents_per_domain.py`): summary tiles, a short "what happens when you switch off" panel, one
  card per domain with four agent tiles (switch, description, running or off status) and an Apply changes button, and a
  live "Scheduled jobs" table. Callback ids are unchanged.
- **Fixed:** the menu-mode callback treated re-created menu buttons as clicks; it now ignores triggers without a click.
- Tests: `tests/test_agent_switch_menu_and_jobs.py`, `tests/test_menu_rebuild_by_scope.py` (347 + 4 passing).
- Not changed: `agent1/pipeline/01_baseline_computation` still baselines every registered table.
- Backup before this change: `/tmp/admin_ui_backup_v8_pre_agents`.

## 2026-12-07 — Violet left panel only (no functional change)

- The left panel is a soft violet wash again (`#f4edfb` to `#e2d1f3`) with white icon chips, plum group labels,
  violet hover and open-group tints, and a solid plum pill for the current page. The content area stays neutral.
- Backup before this change: `/tmp/admin_ui_backup_v7_neutral`.

## 2026-12-07 — Neutral + plum (less violet, no functional change)

- One brand colour only: the 84.51° plum `#542082`, used for the page-title banner, the current menu item, the brand
  block in the menu, primary buttons, focus and the thin accent on card headers. All lighter violets, lavender page
  washes, orchid glows and brand gradients were removed.
- Surfaces and text are now neutral: page `#f4f5f8`, cards white, borders `#e5e7eb` / `#d1d5db`, text `#111827` /
  `#374151` / `#6b7280`. Icon chips, table headers, tabs, secondary buttons and step circles are grey.
- Dashboard agent tiles: plum, blue, cyan and slate top edges; numbers are dark slate. Charts start plum, blue, cyan.
- Backup of the violet version: `/tmp/admin_ui_backup_v6_violet`.

## 2026-12-07 — Colour depth pass (no functional change)

- Wizard pages painted a solid white backdrop (a fixed full-screen div and an old `#ob-wizard-page` rule), so the
  lavender page never showed and the cards disappeared on white. Both are now transparent; wizard cards are white
  with a purple-tinted edge, and the card headers use the soft tint with the purple edge.
- Step circles: inactive steps are pale purple with a medium-purple number and label (were pale grey); borders across
  the app are a slightly more purple tint (`#e0d5ef`, cards `#dccdef`).
- Left menu: solid brand-purple block at the top (white logo tile, white text), lavender wash behind the list,
  stronger purple icon chips, purple group labels.
- Page-title banner has a livelier gradient with an orchid glow. The emoji in page titles was removed (they
  clashed with the banner).
- Backup before this pass: `/tmp/admin_ui_backup_v5_banner`.

## 2026-12-07 — Dropdown fix and richer brand look (no functional change)

- Fixed dropdowns that opened clipped inside cards: `.card` had `overflow: hidden`, which cut off any dropdown menu
  opening inside a card. Cards now use `overflow: visible` (the header and body keep the rounded corners). A check
  of every dropdown on four pages found no ancestor that clips its menu.
- Every page title (`h2`) is now a purple gradient banner. Headings inside cards stay plain.
- The current page in the rail is a solid purple pill with a white icon chip.
- Card headers have a purple edge and a soft tint; table headers are tinted purple; KPI numbers on the dashboard
  tiles are brand purple; secondary buttons use the soft purple instead of grey.
- Page background is a deeper lavender with a purple glow at the top, so white cards stand out.
- Backup of the previous (paler) version: `/tmp/admin_ui_backup_v4_pale`.

## 2026-12-07 — 84.51° brand colours, light navigation rail (no functional change)

- The dark navy rail was replaced by a light rail (white, soft purple tint on the active item, purple icon chips).
  The top-menu mode is now a solid brand-purple bar with a lighter pill for the active item.
- Brand purple `#542082` (taken from the 84.51° logo) is the primary colour: buttons, active items, links, focus
  rings, wizard steps, chart first colour. Mid `#7a3fb5`, glow `#a66ee0`, tint `#f3ecfa`, dark `#431a68`.
- Neutrals are purple-tinted: text `#1c1530` / `#3e3556` / `#6b6384`, border `#e8e3f0`, page `#f6f4fa`.
- Status colours are unchanged and still separate from the brand: emerald pass, amber warning, rose critical.
- `app.py`: Mantine `brand` scale is the purple scale; the shared Plotly template starts with purple.
- `assets/custom.css`: new "84.51° BRAND LAYER" block at the end. Older blocks (navy rail, cyan accents) are
  still in the file but overridden by it.
- Dashboard agent tiles: purple, blue, cyan and indigo top edges (none is a status colour).
- Backups of earlier looks: `/tmp/admin_ui_backup_v3_cyan`, `/tmp/admin_ui_backup_v2_teal`,
  `/tmp/admin_ui_backup_v1_purple`, `/tmp/admin_ui_backup_before_restyle`.

## 2026-12-07 — New look: "Sentinel Ink" (no functional change)

- Own visual identity: a dark navigation rail on the left (default; "Top menu" switches to a dark top bar, and the
  choice is remembered), gradient logo tile, teal accent, an environment chip showing the catalog and schema the
  app reads and writes, soft white cards with large radius, uppercase table headers, pill badges, tinted alerts with a
  coloured edge, a short teal-to-blue accent under every page title, and gradient primary buttons.
- `app.py`: Bootstrap theme DARKLY replaced by the light theme; Mantine light scheme with a teal `brand` scale;
  `nav-mode-store` now defaults to `vertical` (the side rail); one shared Plotly template `sentinel` (white base,
  Inter font, calm colour sequence). Charts that set their own colours keep them.
- `components/sidebar.py`, `components/navbar_dbc.py`: rebuilt look, same component ids
  (`navbar-toggler`, `navbar-collapse`, `toggle-to-vertical-btn`, `toggle-to-horizontal-btn`). Menus are text only.
- `assets/custom.css`: dark-theme rules converted to the light palette, then a "Sentinel Ink" design block at the end.
  AG Grid uses `ag-theme-alpine` (was `ag-theme-alpine-dark`).
- Pages and components: hard-coded dark colours were mapped by use (card background, text, border, status colours).
  Dashboard agent tiles use an even three-column grid with a coloured top edge per agent.
- Palette: ink `#0b1228`, teal `#0d9488` / `#0f766e`, text `#0f172a` / `#334155` / `#64748b`, border `#e5e9f2`,
  page `#f4f6fb`; status: emerald `#10b981`, amber `#f59e0b`, rose `#e11d48`, blue `#3b82f6`.
- Side rail: brand pinned at the top, the middle scrolls on its own, and the workspace chip and "Top menu" button stay pinned at the bottom, so everything is reachable on a laptop screen. Wizard cards are white with a soft shadow.
- Colour roles: brand and actions are cyan (`#0e7490`, `#0891b2`, `#22d3ee`); emerald, amber, rose and slate are used only for
  status (pass, warning, critical, unknown). The dashboard agent tiles use cyan, blue, indigo and violet so none looks like a
  status. Success, warning, danger and info buttons and all badges use soft status tints. Faint text was darkened for
  contrast, and placeholders are readable. Date picker and calendar follow the form field look. Chart colour order
  starts with brand colours and keeps amber and rose last.
- Not changed: the User Guide page (separate dark HTML file), emoji inside page titles and cards.
- Checked: 322 tests pass; the dashboard, side rail, top bar with an open menu and about 30 other pages were checked
  on screen with the database layer stubbed. Pages with real data (charts, grids with rows) were not checked
  on screen after the second restyle.

## 2026-12-03 — Date column recommendation follows the data (no SCD2 override)

- SCD2 tables are no longer forced to `__START_AT`. Every table is ranked the same way:
  days with rows in the last 60 days, then median rows per day; ties go to the partition or
  clustering column, then a real DATE type, then fewer empty values, then `__START_AT`.
- The table's own partition or clustering date column is preferred when it is usable and has
  rows on at least 80% as many days as the best column (`PARTITION_PREFERENCE_RATIO`).
- A column with more than 10% future dates, or fewer than 5 days with rows (weekly/monthly
  exempt), is never recommended and is labelled "Not recommended".
- The AI step can no longer replace a partition/clustering pick, and its prompt no longer says
  `__START_AT` is the landing time. Measured on the three bronze_barrows tables: `__START_AT`
  equals `updated` row for row, so it is the SCD2 sequence value, not the landing time.
- The duplicate-key recommendation keeps `__START_AT` on SCD2 tables whatever date column is picked.
- Picking a non-top column shows its own numbers and why the top pick ranks first.
- Removed the "Reset to recommended checks" button in Modify (Step 2).
- **One validation job for every table.** `agent1-validation` now runs validate (`02_validation_agent`,
  every active table for one date, default yesterday) -> ai_summary (`03_ai_summarization`), daily at 02:00
  New York, instead of one job per table plus a shared worker. It has no ensure_baseline task: baselines
  come from `agent1-baseline-computation` (1st and 15th, onboarding, Modify). Manual runs from Validation
  Results start this job with `fqn` and `business_date`; a date range starts one run per date (job run queue
  on, "skip dates already validated" applied by the app, Cancel cancels every run of the range). No Teams
  alerts in the job. Removed `utils/table_job.py`, the startup reconcile, "Sync job" / "Sync all jobs" in the
  registry and history pages, the job-sync step in onboarding, and `jobs/create_table_jobs.py`; added
  `jobs/retire_table_jobs.py` (dry run by default). Switch-over steps are in `jobs/README.md`.
- A custom baseline (for example 1-31 Oct) is stamped with the day it was saved, so a validation for a date before
  that day found no baseline and every baseline check came back INFO. `02_validation_agent` now falls back to a
  CUSTOM baseline whose window ended before the validated date. Automatic baselines are unchanged.
- `02_validation_agent` computes the baseline that covers the date being validated when the table has none
  (older dates), using the same function the old ensure_baseline task used, so the job stays two tasks.
  Scheduled runs find their baseline and skip it. A failure there is logged and the checks fall back to INFO.
- Recent runs on Validation Results show 5 rows per page.
- Removed the "History" column (and its config-history popup) from Onboarding History. The change log is still recorded in `uc1_config_change_log_b`.
- Fixed `dbc.Spinner(className=...)` in the Validation Results tracker's running-stage icon, which fails on dash-bootstrap-components 2.x.
- Columns that tie with the recommended one (usable, within 1 day with rows and 10% of rows per day)
  are all marked "recommended" in the dropdown. Selecting a column shows information about that column only.
- Bumped the date-advice cache version to 4, so advice cached by older code (including AI-written
  reason text) is discarded and each table is profiled again the next time it is opened.
- The reason text is now always built from the measured numbers; AI-written reason text is no longer
  shown (it called `__START_AT` the landing timestamp and used the column name "updated" ambiguously).


## 2026-12-01 — Fast, general date column recommendations

- Step 1 now ranks current rows by populated days in the last 60 days ending
  yesterday in the schedule timezone (Asia/Kolkata by default), then median rows
  per populated day. Load timestamps are eligible; business-name penalties and
  synchronous artificial intelligence explanations are no longer used.
- One combined format sample and one aggregate cover up to eight candidates.
  Large tables use repeatable percentage sampling, never a row limit for profiling.
  The top two candidates get one additional equality query against the same
  repeatable sample and Delta snapshot, as agreed.
- Recent date partitions are pruned. The note explicitly scopes all metrics,
  including distinct days and empty/future percentages, to those partitions.
- Strongly weekly/monthly columns are exempt from the five-day minimum, as agreed,
  and show a daily-schedule warning. End markers and unsuitable dates remain
  visible but disabled.
- Profiling runs off the request thread; the request waits only for metadata or
  cache results, for at most 1.8 seconds. A one-second interval delivers completed
  results. Connector cancellation limits the first aggregate to 2.5 seconds;
  timeout retries halve the sample with a 60-second timeout. Views never sample.
  Metadata/connection latency still requires live warehouse timing validation.
- The browser preserves user selections, including changes back to the initial
  value. Modify mode uses cached advice or the saved selection without profiling;
  the small **Check again** link bypasses the cache once.
- Profiles are cached for seven days in memory and appended to the configuration
  schema. Apply [create_uc1_date_column_profile_b.sql](../migration/create_uc1_date_column_profile_b.sql)
  manually, binding `config_table` to
  `<TARGET_CATALOG>.<TARGET_SCHEMA>.uc1_date_column_profile_b`. No source writes or
  destructive statements are introduced. Missing cache migration errors are logged.
- Existing key recommendations run in the background without delaying the date
  answer. Registry fields and later onboarding steps are unchanged.
- Superseded weighted-score/artificial-intelligence date tests were replaced by
  focused general-ranking, sampling, cache, timeout and browser-selection tests.
  Real warehouse performance validation is blocked by development access
  (HTTP 403); no live timing guarantees are claimed.

## 2026-07-30 — Auto-refresh OFF + Spinners + Cost Page

Files changed:
  dashboard.py      : disabled=True on interval, data=True on store,
                      dcc.Loading wraps agent summary + 4 agent sections
  ai_insights.py    : dcc.Loading with custom_spinner replaces dbc.Spinner
  quality_score.py  : disabled=True on interval, data=True on store,
                      dcc.Loading wraps qs-page-content
  status.py         : disabled=True on interval, data=True on store,
                      dcc.Loading wraps status-page-content
  pipeline_health.py: disabled=True on interval, data=True on store,
                      dcc.Loading wraps ph-page-content
  navbar.py         : Added Cost Analysis under Reports dropdown
  cost.py           : NEW FILE — full cost analysis page

New components:
  cost.py — sections: controls, summary cards, daily trend chart,
             efficiency chart, run detail table, assumptions footnote
  App cost sourced from system.billing.usage (3 app IDs)
  Agent cost = duration_seconds/3600 × 4 DBU/hr × $0.30/DBU

Open items resolved:
  None this session

New open items:
  Cost efficiency chart x-axis µ$ display (Plotly tickvals workaround applied)