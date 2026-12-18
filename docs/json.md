# JSON contracts

All structured output is one JSON object on stdout, with no terminal report mixed into it. Unexpected input, policy, Git, or filesystem failures produce a sanitized result rather than a traceback. Expressions, included paths, credentials, endpoint URLs, repository and file paths, ref names, and finding excerpts are never included.

## Inspection version 1

These commands produce the inspection schema:

```bash
telonion check --json
telonion check --all --json
telonion check --staged --json
telonion check --live --json
```

| Field | Meaning |
|---|---|
| `version` | Integer `1`. |
| `source` | `history`, `staged`, or `preview`. |
| `decision` | `passed`, `held`, or `incomplete`; exit status is respectively `0`, `1`, or `2`. |
| `reasons` | Sorted, unique stable reason codes. A pass has an empty list. |
| `complete` | Whether the requested inspection completed. |
| `policy_mode` | `default`, `allow`, `release`, `unapproved`, `unread`, or `mixed` for a combined preview. |
| `word_list_available` | Whether private-word policy was loaded; credential-only checks can still pass. |
| `commits` | Commits read; zero for a staged check. |
| `added_lines` | Added Git lines read. |
| `new_paths` | Added or renamed path names read. |
| `opaque_files` | Opaque path/object versions read. |
| `approved_files` | Opaque versions approved for the selected release destination. |
| `findings` | Counts for `private_word`, `credential`, `code_file`, and `credit_line`. |
| `finding_truncated` | Optional reason-code array for categories that reached the interactive hook's finding limit. The hold is conclusive; counts cover the portion read. |
| `receiver_listing` | `verified`, `fallback`, `last_fetch`, or `not_used`. |
| `ref_updates` | Proposed updates, for a push preview. |
| `destinations` | Preview only: an array of inspection objects, one per negotiated destination. The outer object aggregates their counts and reasons. |

Common hold reasons include `private_word`, `credential`, `code_file`, `credit_line`, `destination_unapproved`, `file_unapproved`, `rewrite`, `lfs_transfer`, `transfer_unapproved`, and `hook_failed`. Incomplete reasons include `invalid_arguments`, `repository_unavailable`, `policy_unavailable`, `message_unavailable`, `history_incomplete`, and `inspection_incomplete`.

Example staged hold:

```json
{"version":1,"source":"staged","decision":"held","reasons":["private_word"],"complete":true,"policy_mode":"default","word_list_available":true,"commits":0,"added_lines":1,"new_paths":1,"opaque_files":0,"approved_files":0,"findings":{"private_word":1,"credential":0,"code_file":0,"credit_line":0},"receiver_listing":"not_used"}
```

## Status version 1

`status --json`, `status --strict --json`, and `status --release REMOTE --json` return `version`, `source` (`status`), `decision`, `reasons`, `complete`, and `repositories`. Each repository entry contains:

- `decision`, `reasons`, `complete`, `policy_mode`, and `word_list_available`;
- `hook_health`, an object keyed by `pre-push`, `pre-commit`, and `commit-msg`;
- `destinations`, mode-only objects without remote names;
- `approved_files`, the applicable count.

Repository entries have no name or path. Ordinary status remains a report: an unhealthy `held` result exits `0`. Strict or release status exits `1` for unhealthy results. Malformed settings and operational failures produce `incomplete` and exit `2`. Multiple repositories are always reported, even when another has malformed policy.

## Word-list lint version 1

`words --lint --json` returns:

- `version` and `source` (`words`);
- `decision`: `passed` when validation has no failures, otherwise `incomplete`;
- `warning_count`, `failure_count`, `warnings`, and `failures`;
- `counts`: `patterns`, `allow_lines`, `exact_exceptions`, and `included_files`.

Each diagnostic has a stable `code` and a sanitized `location` containing only a list label and line information. Warnings include `literal_fallback`, `regex_warning`, `duplicate_include`, and `include_cycle`. Failures include `policy_unavailable` and `invalid_policy_setting`. Human lint output uses the same counts and diagnostics. Warnings alone exit `0`; any failure exits `2`.

## Directory version 1

The existing directory object is unchanged: `version`, `source` (`directory`), `decision`, `destination_id`, `tree_digest`, `files`, `binary`, `binary_approved`, and `reasons`. Passed and held inspections include the current tree digest; incomplete inspections have zero counts and a null digest. `--expect-destination-id` and `--expect-tree-digest` add the complete hold reasons `destination_mismatch` and `tree_mismatch`. Malformed expected values return `invalid_arguments`.

## Git receipt version 1 additions

Existing receipt fields and storage rules are preserved. Receipts now also carry `receiver_listing` and `finding_counts` so a live JSON result can be produced from the same decision record. An interactive hold stopped at its finding limit also records `finding_truncated`. Directory receipts use the directory schema above and are unchanged.
