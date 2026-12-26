# wechat-social-assistant Commands

Use these commands through the local `wsa` CLI. Prefer read-only commands before running commands that mutate local state.

## Read-Only First

- `wsa status` - inspect database, screenshots, logs, and watch state.
- `wsa ui` - open the loopback-only read-only collection quality dashboard (use `--no-browser` on headless hosts).
- `wsa captures-dir` - show the resolved screenshot directory and whether it comes from an environment override, settings, or automatic iCloud/local fallback.
- `wsa audit` - inspect local table counts and storage paths.
- `wsa connectors` - inspect AX, ScreenCaptureKit, window, and screen capture availability.
- `wsa benchmark perception` - run privacy-safe AX/speaker/stability regression fixtures.
- `wsa backup --out PATH --yes` - create a consistent SQLite backup after confirmation.
- `wsa backup --encrypt --yes` - create an OpenSSL-encrypted backup using `WSA_BACKUP_PASSPHRASE`.
- `wsa ocr-review --max-confidence 0.75` - list low-confidence OCR observations for human review.
- `wsa contacts --query NAME` - find known contacts, groups, speakers, organizations, and identity hints.
- `wsa brief NAME` - summarize one contact or matching set of contacts.
- `wsa dashboard` - render the daily relationship operating dashboard.
- `wsa cockpit --dry-run` - preview the full relationship cockpit using current DB plus safe source previews.
- `wsa quality --contact NAME` - render evidence-backed relationship quality, risks, gaps, and next actions.
- `wsa candidates --min-confidence 45` - discover group/event relationship candidates without writing by default.
- `wsa sources --contact NAME` - list locally imported relationship sources for a contact.
- `wsa weekly-report --date YYYY-MM-DD` - render a weekly relationship report.
- `wsa feedback-list --contact NAME` - review auditable local feedback.
- `wsa next --contact NAME` - show the highest-priority follow-up draft for a contact.
- `wsa suggest --contact NAME` - render a follow-up suggestion table.
- `wsa profiles --contact NAME` - render contact-centered relationship profiles.

## MCP Read-Only Server

- `wsa-mcp` - run the MCP stdio server when the package console script is installed.
- `python3 -m wsa.mcp_server` - run the same MCP server from a source checkout.

The v1.4 MCP server adds read-only `get_perception_diagnostics`, `capture_preview`, `list_evidence_candidates`, and `get_privacy_policy`; `capture_commit`, `purge_expired_captures`, and `create_encrypted_backup` are confirmation-gated writes alongside `record_feedback`, `confirm_relationship_candidate`, and `record_ocr_review`. Host-intelligence tools: read-only `list_contacts` (tag/category filters) and `get_contact_context` (full contact context packet), plus confirmation-gated writes `record_contact_enrichment` (`record contact enrichment`), `create_outreach_drafts` (`create outreach drafts`), and `update_outreach_draft` (`update outreach draft`). Outreach drafts follow a draft→approved→sent lifecycle; WSA never sends messages, and `send_mode=computer_use` only marks user-approved drafts a computer-use host may type into WeChat. Exact confirmation text is documented in the tool schema. The launcher restricts file paths to `WSA_ALLOWED_ROOT`.

## Confirm Before Running

- `wsa ingest --contact NAME --text TEXT` - adds manual text to the local database.
- `wsa ocr-review --observation-id ID --action accept|reject|correct --yes` - applies a confirmed OCR review; `correct` also requires `--corrected-text`.
- `wsa candidates --sync` - persists discovered candidates to the local pending queue.
- `wsa candidate-confirm NAME --source-chat GROUP --yes` - promotes a reviewed candidate to confirmed.
- `wsa feedback NAME ACTION` - records user feedback such as `mark_done`, `snooze`, `too_pushy`, or `good_draft`.
- `wsa import-image PATH --contact NAME` - OCRs screenshots and stores evidence.
- `wsa import-obsidian --vault PATH --yes` - imports manual enrichment edited in Obsidian contact notes.
- `wsa import-source PATH --yes` - imports user-provided local contacts, calendar files, meeting notes, Obsidian notes, or email files.
- `wsa import-wechat-archive --yes` - imports selected WeChat archive manifest metadata as local relationship sources.
- `wsa cockpit --yes` - imports contact notes and WeChat archive metadata, refreshes derived data, and writes the cockpit report.
- `wsa export-data --out PATH --yes` - writes a redacted local JSON data export; add `--raw` only when explicitly required.
- `wsa privacy policy` - show local retention/redaction policy.
- `wsa privacy purge --retention-days N --dry-run` - preview capture retention cleanup.
- `wsa delete-contact NAME --dry-run` then `--yes` - previews or deletes one contact's local records.
- `wsa capture --contact NAME --mode window` - captures the frontmost window and runs Vision OCR.
- `wsa capture --contact NAME --mode accessibility` - reads two stable AX frames first and automatically falls back to window OCR when AX is unavailable, empty, or unstable. Use `--stable-frames 1` for a single frame.
- `wsa quick-capture` - immediately captures the current screen with shortcut-friendly defaults.
- `wsa captures-dir PATH --create` - save an explicit screenshot directory; `wsa captures-dir --clear` restores automatic iCloud/local resolution. Ask for confirmation before changing it.
- `wsa watch-interval 10` - saves the default polling interval for future `wsa watch` runs that omit `--interval`.
- `wsa watch --interval 60` - starts explicit foreground WeChat polling.
- `wsa stop-watch` - stops matching local watch processes.
- `wsa analyze` - refreshes derived data and writes report files.
- `wsa export-obsidian --yes --vault PATH` - writes Markdown files into an Obsidian vault.
- `wsa reset --dry-run` then `wsa reset --yes` - previews or clears local memory.

## Wrapper

Use `scripts/wsa_run.py` when an agent needs a guardrail around command execution. It lists allowed commands with `--list-commands` and requires `--confirm` for write or process-control commands.
