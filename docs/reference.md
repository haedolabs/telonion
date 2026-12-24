# Telonion reference

The full rules, settings, and limits. The overview is the [README](../README.md).

## What it reads

Every commit the remote does not hold yet, each on its own:

- the lines each commit adds, the names of the files it adds or renames, its message, and its author and committer;
- the actual tag objects sent, including nested or renamed tags, their messages and taggers, and the names given to refs on the remote. A new name for a tag object the receiver already advertises still gets a name check. Telonion skips the annotation only for an exact advertised object ID.

A word that a later commit removed is still in the commit that added it, so it still stops the push. The hook asks for the receiver's current refs (`git ls-remote`), so a remote that was deleted and made again empty is read as empty. Only a listing that Git attributes to the negotiated push endpoint can narrow the inspection. If the listing is unavailable or its source is uncertain, Telonion reads the pushed history in full. Git replacement refs never substitute a different object for inspection.

Git can omit the patch for a renamed and edited file. When the new version is text, Telonion compares both blobs and checks its added lines at the new path. An embedded carriage return does not end an added Git line. Telonion reads the complete stored commit message by its byte count, in its declared encoding or UTF-8. Author and committer identities are checked for both private words and credentials. An embedded merge tag is checked with its containing commit, including its message and credit lines. A short object read stops the check.

Before a commit, the pre-commit hook checks the staged additions (`git commit -a` and `git commit <file>` included), names of added or renamed files, author, and committer. The commit-msg hook reads the whole message draft, including comment lines and text below Git's scissors line. Git does not tell the hook which cleanup options the caller selected. A line that Git would later remove can stop the commit. The push check reads the stored message.

## Preview

`telonion check --live` previews `git push` using Git's dry run. Git selects the push URL, branches, and tags. The dry run gives Telonion the same proposed updates as a real push. It contacts the remote, runs no repository hook or uploader, and sends no ref updates. Its decision applies to those refs and that view of the remote. A repository's own check or the remote can still refuse a real push.

`check --live --remote release main:refs/heads/stable refs/tags/v1` previews that remote and those refspecs. `--follow-tags` includes the tags Git selects; Git's `push.followTags` setting also applies. With no arguments, Git chooses its usual push remote and refs. With refspecs and no `--remote`, the preview uses `origin`.

`telonion check [TIP]` is an offline estimate against the last fetch from `--remote` (default `origin`). `check --all [TIP]` reads all history reachable from that tip. Both include local tags that might follow the commits. An estimate cannot fetch missing objects from a partial clone: if a required object is unavailable, the check is incomplete. A requested history that reaches a shallow boundary is incomplete; an incremental inspection that stops at or above that boundary remains valid. Neither estimate grants destination or file approval. `check --staged` reads the index; `-m MESSAGE` or `-F FILE` adds a message to that check.

## Structured results and policy linting

`check --json` works with offline, `--all`, `--staged`, and `--live` inspections. `status --json` also works with `--strict` and `--release`. Each writes one version 1 JSON object with stable `passed`, `held`, or `incomplete` decisions and exit `0`, `1`, or `2` for inspections. Status retains its report, health, and operational-error semantics. Live previews include a destination array; status includes every selected repository. JSON contains counts and health, never expressions, credentials, paths, endpoint URLs, ref names, or excerpts. The complete contract is [json.md](json.md).

`telonion words --lint [--json]` validates required sources, UTF-8, includes, expressions and literal fallback, `publish-exact`, empty required policies, and typed settings. Duplicate includes and cycles are warnings because runtime reads each included file once. Invalid expressions retain their literal-fallback behavior and are warnings, not failures. Diagnostics name only the list and line. Warnings alone exit `0`; failures exit `2`.

Large patches and length-framed Git object batches are streamed, and opaque blobs share batched readers. Address masking recognizes nonspace fields in linear passes. JSON inspections retain finding counts without retaining their excerpts. Push and commit hooks stop after 30 findings of one kind, once their hold is conclusive; their reports and receipts mark `finding_truncated`, and counts cover what was read. Offline and staged JSON inspections remain unlimited. `benchmarks/run.py` reproduces the synthetic runtime, memory, subprocess-count, decision, and count comparisons; no timing threshold is part of the test suite.

## Repository window and Local Models Hub

`telonion gui -C REPO` opens a read-only **Blocked** and **Permitted** view at `http://127.0.0.1:31337/`. `--no-open` prints the address. `--port PORT` selects another port; `--port 0` asks for a free one.

Reloading reads the configured content rules, exceptions, and destination approvals. Private-word patterns, word-list exceptions, exact directory exceptions, and hash-bound approvals appear as counts. Allowed code paths and remote names are masked. A changed, missing, or withdrawn endpoint appears under **Blocked**. An approved release endpoint still requires blocking private-word patterns; the page shows that hold separately from approval. A permission applies only to its own rule. The page does not inspect a proposed push, show past decisions, or contact a remote; use `telonion check` for an inspection. One-push environment overrides apply to the push that receives them.

The window stays bound to the worktree and Git directories it opened. If the checkout disappears, another repository replaces it, or its policy becomes unreadable, the page shows **Policy unavailable** and the native viewer receives no terms.

On macOS, **Reveal terms** appears when the lists contain private-word patterns or `allow:` exceptions. After Touch ID or the Mac account password, Telonion brings its read-only window forward. If the browser keeps keyboard focus, select the Telonion window. Only the focused window shows terms from the current main, repository, and included lists. Recognized credentials and endpoint addresses stay masked. `publish-exact:` values and file approvals stay count-only. Switching away from the displayed terms, locking the Mac, or reaching 60 seconds after authentication closes the window.

The first reveal after the GUI starts builds the viewer with Apple’s Command Line Tools. macOS removes unused temporary files after a few days, so a later reveal builds it again when it is gone. After authentication, Telonion rereads the policy and passes the terms through a private pipe only if the read completes. The browser, hub, and logs receive no list entries. The source lists retain their normal file permissions.

`telonion extension install -C REPO [--port PORT]` registers that worktree and a fixed port (default `31337`) with Local Models Hub. Choose **Start** in the dashboard or menu-bar app, then open **Telonion™**. The menu links to both sections without reading or receiving the policy. `telonion extension start -C REPO [--port PORT]` does what **Start** does: it opens the window for that checkout and port, which must match the registration when there is one, and succeeds if that window is already running. A window opened before the checkout was replaced or Telonion was updated does not count: stop it first. `telonion extension stop -C REPO [--port PORT]` takes the same paths, stops the open window, and keeps its registration. For a foreground GUI, Ctrl-C also stops it.

On macOS, `extension install` also writes a login item, `~/Library/LaunchAgents/com.haedolabs.telonion.plist`, that starts the registered window at each login from the next one on, without opening a browser. It runs `extension run -C REPO --port PORT`, which checks that the repository and port match the registration, then serves the window in the foreground. `extension stop` leaves the login item in place, and `extension remove` deletes it. A login item that Telonion did not write is left alone, and the command stops. The login item belongs to the hub’s own state folder: a registration made with another `$LOCALMODELS_STATE` neither writes nor deletes it. The login item runs with macOS’s own environment and the folder of the Git in use at registration, so select a word list with a `telonion.words` setting, not `$TELONION_WORDS`.

The version 1 manifest is `extensions/telonion.json` in the hub’s state folder (`~/Library/Application Support/LocalModels`, or `$LOCALMODELS_STATE`). It binds the loopback page, command, and original directory identity. Starting from the hub uses its environment; a repository `telonion.words` setting selects the same list across launchers. `localmodels ext check` verifies the manifest and running menu. `telonion extension stop` validates that registration and can stop the original window after its checkout moves or disappears; it refuses a replacement checkout, an unrelated service, or an invalid manifest. A directory is recognized by its inode and creation time, and by its device number only where no creation time is available, because a restart can change that number. Older manifests still support ordinary stops, but moved-checkout recovery requires removing and re-registering the extension first. `telonion extension remove` unregisters the window. To change repositories or ports, stop the window, remove the registration, and install it with the new settings. Do the same after an update, to register the new version, and after moving the checkout or the Python it runs on; give `extension stop` the path that a moved checkout had when it was registered. When anything else is at that path now (another checkout, a link, or an empty folder), remove the registration first and then stop the window.

## Destination and file approvals

| Command | Effect in this repository |
|---|---|
| `telonion destination origin` | Approve the named remote and its current push endpoint. The first rule holds every other destination until approved. |
| `telonion destination --release release` | Approve that endpoint and require private-word patterns and approval for every opaque file version. |
| `telonion destination --remove release` | Withdraw the destination. Removing the last one leaves all destinations held. |
| `telonion approve release docs/guide.pdf` | Approve the committed file at `HEAD`. The working copy is not used. |
| `telonion approve --at REV release docs/guide.pdf` | Approve the version in a particular outgoing commit. `--remove` withdraws that file approval. |
| `telonion status` | Show the rules, including a remote whose endpoint has changed. |

Use `-C DIR` to select a repository. An explicit checkout supplies its own index, objects, policy, and receipt store, even when a different repository's Git operation started the command. An empty, missing, or non-directory explicit selection is rejected before configuration is read or changed. Git's own commit hooks still read the index Git prepared for that commit.

A destination needs a remote name made of letters, digits, dots, underscores, or hyphens, starting with a letter or digit, and one push URL. Give separate endpoints separate names. An address pushed directly is not a named approval. Telonion binds Git's effective push URL, including push URL rewrites. Local paths bind to their resolved location, with home-relative paths expanded as Git expands them and filesystem aliases and symbolic links resolved. Different transports remain different endpoints. Approval identifies a configured endpoint; it does not establish the server's ownership or visibility. A home-relative approval recorded before 0.5.2 can intentionally appear changed because its old identity was computed incorrectly; review and renew it.

File approvals bind the remote name, endpoint, repository-relative path, and full Git blob ID. A rename, a new version, or a change of destination needs its own approval. Every outgoing version counts, even if a later commit deletes it. Approval cannot clear a readable content finding. The bindings live in the repository's Git config (`telonion.destination` and `telonion.approvedFile`), shared by its worktrees. Endpoint and file identities are stored as hashes. Repositories without destination rules keep their existing endpoint policy.

## Inspect a publish directory

`check -C REPO --directory STAGE --destination TARGET --json` reads the directory the publisher has prepared. `STAGE` is relative to the caller's working directory, independent of `-C`. It can be outside the source repository. Every regular file and directory under it counts, including dotfiles, ignored files, and empty directories. Git's index, history, hooks, and remotes are not involved. Add `--expect-destination-id ID` or `--expect-tree-digest DIGEST` to reverify a previously accepted destination identity or tree. A mismatch is a complete hold with `destination_mismatch` or `tree_mismatch`; malformed expectations and incomplete fresh reads remain incomplete. No network is used.

`REPO` supplies the [word lists](#the-word-list), `allowCode` rules, and repository-local approvals. Telonion reads the effective settings together and checks the config and word-list files for changes during policy loading. A detected change returns `policy_unavailable` with no tree digest.

Build `TARGET` from the **actual upload settings**: `cloudflare-pages/ACCOUNT/PROJECT/ENVIRONMENT/BRANCH`. Use the 32-hex-digit account ID, the lowercase project slug, `production` or `preview`, and the exact branch for either environment. Uppercase and lowercase hex identify the same account. Preserve the branch spelling, including capitals and slashes; use printable non-space characters and no empty, `.` or `..` path segments. The string is not a URL. Changing any field identifies a different destination. Telonion makes no request to Cloudflare.

```bash
target="cloudflare-pages/$account_id/$project/preview/$branch"
telonion destination -C "$repo" --publish "$target"
telonion approve -C "$repo" --directory "$stage" --destination "$target" -- assets/logo.png
telonion check -C "$repo" --directory "$stage" --destination "$target" --json
```

- **Destination approval is required**, even for a text-only or empty stage. Register each site separately. `destination --remove --publish TARGET` withdraws approval. These approvals have no effect on Git pushes.
- **File approval** binds the destination ID, full stage-relative path, and SHA-256 of the file bytes, without Git filters or line-ending conversion. Supply the path as it appears in the tree, with `/` separators and no empty, `.` or `..` segments. `approve --remove` withdraws that version even while the destination is disabled. The command says if those bytes had no approval. Other versions keep their approvals. Removing a destination holds all its files; re-registering the same target retains its earlier file approvals. Only hashes are stored, in `telonion.publishDestination` and `telonion.publishFile` in the repository's local Git config.
- **Content checks** cover relative names, UTF-8 text line by line, key filenames, and the usual host/install code filenames. Invalid UTF-8, non-text control bytes, and common document, archive, and media filenames require binary approval. Invalid bytes and non-text controls separate readable spans. Telonion checks each span at its original line number. Only an intact text line can use `publish-exact:`. Binary approval does not clear a private path, a credential, or a text finding. Telonion does not decode images or unpack documents.
- **Entry types:** regular files and directories only. A symbolic link (including at the stage root), FIFO, device, or socket makes the inspection incomplete. Directory mode needs filesystem support for descriptor-relative opens without following links.

### Result for the publisher

`--json` writes one JSON object and no findings to stdout. Without it, a person gets a summary and masked locations. `--receipt` also saves the JSON object, mode `0600`, under the source repository's common Git directory in `info/telonion-receipts/`. A linked receipt store or a store that overlaps the inspected stage returns `receipt_unavailable`. No record is saved by default. Keep redirected stdout outside the stage.

| Exit | `decision` | `tree_digest` | Meaning |
|---|---|---|---|
| `0` | `passed` | digest | The whole tree was read and its required approvals were present. |
| `1` | `held` | digest | The whole tree was read; `reasons` gives every applicable policy category. |
| `2` | `incomplete` | `null` | The command, policy, read, or requested receipt could not be completed. Counts are zero. |

The version 1 object has `version`, `source` (`directory`), `decision`, `destination_id` (`sha256:` plus 64 hex digits, or `null` when unidentified), `tree_digest`, `files` (regular files), `binary` (files requiring approval), `binary_approved`, and `reasons` (sorted, unique codes). A pass has no reasons. Holds use `destination_unapproved`, `binary_unapproved`, `private_word`, `credential`, and `code_file`. Incomplete reasons include `invalid_arguments`, `invalid_destination`, `repository_unavailable`, `policy_unavailable`, `directory_unreadable`, `directory_changed`, `unsupported_entry`, `unsupported_filesystem`, and `receipt_unavailable`. No file path, target string, per-file hash, excerpt, or word-list value enters the object.

To compute `destination_id` independently, UTF-8 encode these six fields: `publish-destination-v1`, `cloudflare-pages`, lowercase account ID, project, environment, and branch. Join them with single NUL bytes (no trailing NUL), hash with SHA-256, and prefix the lowercase hex result with `sha256:`.

**Digest format (`tree-v1`).** Start SHA-256 with the ASCII bytes `telonion-tree-v1` and one NUL byte. Sort all entries by their raw root-relative pathname bytes, in unsigned byte order, using `/` as separator. For each entry, append ASCII `D` (directory) or `F` (regular file), an unsigned 8-byte big-endian path length, and the path bytes. For a file, also append the 32 raw bytes of SHA-256 of its exact contents. Return `tree-v1:sha256:` plus the lowercase hex digest. The root's own name, timestamps, permissions, and enumeration order do not enter the hash.

The publisher stages and freezes the directory, inspects it, gets human approval for the destination and tree digest, uploads those same bytes, and verifies the live result. A rebuild calls for another check. Telonion reads from open file descriptors and checks the entries again before returning; changes it detects invalidate the digest. This is a local decision about a supplied tree and target, not a filesystem lock or proof of an upload.

## Inspection receipts

The hook and live preview report what they read, which destination rule applied, the number of opaque file versions, and any missing approvals. The version 1 Git receipt retains `name_only` as the count of these versions, including external pointers. For example:

```text
Telonion: the push to release is stopped
  2 commits, 34 added lines, and 1 new file name read
  28f49da docs/guide.pdf: this version has no approval for release
  approved destination (release)
  1 opaque file version; readable blob text checked
```

`telonion check --live --receipt` saves the decision for one preview. Setting `TELONION_RECEIPT=1` saves receipts for both `telonion check --live` and `git push`. Directory checks require the `--receipt` flag to save a receipt.

Each Git receipt is a separate JSON file (mode `0600`) in the common Git directory's `info/telonion-receipts/`. A linked receipt store stops the requested write. The receipt records the time, source, masked remote label, policy, decision, reason categories, and counts. It contains no excerpts, file names, URLs, or list values. A receipt describes Telonion's local decision, not delivery. No receipt is kept by default.

## What stops a push

- A word or pattern from your private list: names, places, account numbers, or anything else that must stay private.
- A credential in a fixed format: GitHub, AWS, Slack, Anthropic, OpenAI, Google, Stripe, npm, and Hugging Face tokens and keys, or a private key block.
- A quoted or unquoted literal of at least 12 non-whitespace characters assigned to a password name. A token, key, or secret name also requires a digit. JSON keys and `--name=value` shell options count. A value made entirely of `$NAME`, `${NAME}`, or `{name}` references, including dotted names inside braces, can be quoted or unquoted. Under token, key, and secret names, recognizable file paths count as references, even with digits or variables: `../config/v2/key`, `/etc/app/v2/key`, and `config/v2/key.txt`, for example. A leading slash alone does not identify a path. Fixed credential formats are checked everywhere, including in a path.
- A file that holds keys by its name: `.env`, `id_ed25519`, `*.pem`, `credentials.json`, and others.
- A new file that makes code run on a hosting service or on install, such as a GitHub workflow, `package.json`, `setup.py`, `pyproject.toml`, or a `Makefile`, unless the repository lists it: `git config --add telonion.allowCode pyproject.toml`.
- A push that rewrites or deletes a branch on the remote, or lands on a remote commit this checkout has never seen. `TELONION_ALLOW_REWRITE=1` lets one through on purpose, and `git config telonion.allowRewrite true` turns the rule off for a repository.
- With `git config telonion.holdCredits true`, for one repository or with `--global` for every one: a line in a commit or tag message that credits a coding assistant. That is a `Co-Authored-By:` or `Assisted-by:` trailer, whoever it names, or a line that opens with "Generated with" or "Generated by", after any symbols. It is off by default, since a repository can have people as co-authors, and `false` in one repository turns it off there. `check` lists them as credit lines.
- An unapproved destination or file version when the repository requires approval. A ref pointing directly or through a tag to an object other than a commit is held for lack of an inspection.

A private word, a credential, or a file that holds keys by its name stops a commit. Its message is also read for a credit line when `telonion.holdCredits` is true. A new file that runs code waits for the push.

Telonion masks paths, tag names, and remote labels before adding them to diagnostics. A field with a private-key boundary and findings inside an observed key block show only `[credential]` in place of the excerpt. Other findings keep their masked context. Telonion omits addresses and gives a short reason for Git failures; Git and repository hooks have their own output. A finding identifies its place:

```
private word: 3441baa notes/plan.md:4: the [private] notes
credential (a GitHub token): 3441baa conf.py:1: [credential]
```

## The word list

One pattern a line in UTF-8, with or without a byte-order mark. Invalid UTF-8 or a NUL makes the list unreadable. A pattern is a regular expression, in which capitals and small letters match alike. A line that is not a valid expression, including one with an oversized repetition, is read as plain text. Compiler warnings are contained at the pattern boundary and never expose the expression. An `allow: <pattern>` match permits only blocked matches it entirely contains in the original text. A line that starts with `#` is a note. The list lives outside every repository, at the first of these that is set:

1. `$TELONION_WORDS`;
2. `git config telonion.words` (the repository's setting, then the global one);
3. `~/.config/telonion/words.txt`.

A relative `telonion.words` Git setting starts at the selected worktree root, or at the Git directory for a bare repository. A relative `$TELONION_WORDS` starts in the reader's working directory: the caller's for direct checks, or the hook's for a live preview or push. An absolute path selects the same environment list from any directory.

`telonion words --init` makes the list, readable by you alone. `telonion words` counts its lines and never prints them.

A list selected by an environment variable or Git setting is required. If it disappears, pushes, commits with the checks enabled, and checks stop. Without a selected or default list, ordinary credential-only checks still run. A Git release destination always requires at least one private-word pattern. To require particular list sources for all inspections, including publish directories, use `git config --local --add telonion.requiredWordList main` or `repository` (repeat for both). A missing required source, no blocking patterns in the required policy, or an unknown source name makes policy unavailable.

A repository can also keep a list of its own, among git's own files, so it is never committed: `.git/info/telonion-words`, shared by the repository's worktrees. Its patterns add to the main list, and its `allow:` lines apply to that repository alone, so one project's ordinary words can pass there without passing everywhere. `telonion words --init --here` makes it.

For a prepared directory, a repository's own list or a file it includes can contain `publish-exact: "  public label: sample."`. The value is a nonempty JSON string. It must match a complete original UTF-8 text line (without its line ending) or a complete stage-relative path, including capitalization and whitespace. This comparison precedes the regular-expression allowances. The string applies only to private-word findings in that repository's prepared directories. Git checks, diagnostic masking, credential checks, and destination and binary approvals keep their usual rules. A malformed entry or one in the main list makes the policy unreadable.

`include: <path>` in either list reads another file as part of that list, under the same rules, so a list that a project writes for itself, such as names kept outside every repository, is read where it is, never copied in. The path starts from `~` or from the folder of the list that names it. An included file is read once, however many lines name it, and its own `include:` lines are read too. An included file that is missing or cannot be read stops every push and every commit, as a list that cannot be read does; the message names the list and the line, never the path, since the path is a line of a private list. `telonion words` and `telonion status` count the included lines with the rest, and print none of them.

## Every repository

`telonion install` writes pre-push, pre-commit, and commit-msg. An existing hook moves beside Telonion's as `<name>.chained` and gets Git's arguments and input. Both must pass. Commit hooks and ordinary pre-push checks in repositories without destination rules run first. A pre-push hook in a repository with destination rules waits for inspection. Each wrapper runs the first `python3` on `PATH` that is not inside a virtual environment (a folder with `pyvenv.cfg` above its `bin`), so a hook never depends on another application's environment; with none on `PATH`, `/usr/bin/python3`.

The standard Git LFS pre-push hook uploads objects to a separate service. Telonion recognizes its `git lfs pre-push` invocation as a transfer hook; identify other upload hooks with `git config --local telonion.transferHook true`. Without destination rules, a transfer hook runs only after the Git inspection passes. With destination rules, a recognized transfer hook or an outgoing LFS pointer holds the push: Git endpoint approval cannot authorize that separate transfer. Approving a pointer as a file cannot release it. Custom hooks are trusted local programs; Telonion does not sandbox them.

`telonion status` checks the wrapper's exact bytes, structure, filesystem entry, execute permission, Python executable, and readable launcher. A marker in an unrelated program does not make that program Telonion's wrapper, and a converted CRLF wrapper is not healthy. Supported 0.4 and Push Gate wrappers still call the current inspector and are replaced as out of date. `install --update` refreshes the wrapper and updates commit hooks only where installed. An executable hook retained or adopted by installation is recorded under `telonion.requiredHook` in local Git config. Its absence or loss of execute permission stops its operation; the live preview checks for it without running it. Dangling links and ambiguous duplicate hooks require a person to resolve ownership. Installation preserves the original hook until the replacement is ready. `uninstall` restores the repository's hooks. If restoration is interrupted, either `install` or `uninstall` can resume it after verifying the original hook's filesystem identity. Both commands leave the hooks and the selected pin in place when `core.hooksPath` is set.

`install --pin` copies the command and its runtime files to `~/.local/share/telonion/releases/` and records their digest in the repository's `telonion.hookRelease`. The wrapper verifies that copy before running its launcher; the live preview uses the same copy. Missing or changed files stop inspection. Run `install --pin --update` from a tested version to select it without adding commit hooks. An install without `--pin` retains the selected version. `install --repair` rebuilds only that selected digest from matching source, preserves the damaged directory under a `.damaged-*` name for diagnosis, and never silently upgrades. All repositories sharing that runtime keep the same selected digest, and repair fails closed if the source digest differs or the replacement cannot be verified.

`status --strict` exits `1` when any selected path is not a repository, selected word policy cannot be read, the pre-push hook is not in place, commit hooks are not in place while commit checking is enabled, or an approved endpoint has changed or is unavailable. `telonion.checkCommits false` makes the commit hooks optional. No private word list is required for credential-only operation. Without `--strict`, `status` remains a report; an operational error still exits `2`.

`status --release REMOTE` checks readiness for a release push: the named endpoint must be approved in release mode, private-word patterns available, the push wrapper current, any pin verified, and enrolled chained hooks executable. Only the requested endpoint's identity affects this readiness check. Relative environment word lists resolve from the repository root, as they do for its hook. Boolean settings are validated with the same typed reads used by previews and pushes. A recognized separate upload hook makes the release unready even for a text-only push. Add `--strict` to require commit hooks as well when commit checking is enabled. A health failure exits `1`; unreadable Git settings or malformed approval records are operational errors (exit `2`). One malformed selected repository does not prevent reports for the others.

A repository that holds private words on purpose, and is never made public, can turn the commit check off: `git config telonion.checkCommits false`. Its pushes are still read.

`telonion template` puts the hooks in git's template, so every repository made with `git init` or `git clone` from then on has them. The effective global `init.templateDir` is read with includes. When git has no template folder set, Telonion prepares `~/.config/telonion/template` from Git's default template and sets `init.templateDir` after the hooks are ready. An existing hook from another tool in the target folder stops the setup. Migration and removal update the configuration file that actually selected the template, including an included file. `telonion template --off` takes the hooks out again. `telonion template --update` brings the hooks there up to date and adds no commit check.

## The old name

Telonion was called Push Gate until version 0.4.0. Nothing it set up under that name stops working:

- `pushgate` still runs Telonion, so every hook Push Gate wrote still reads every push and commit.
- A hook Push Gate wrote counts as Telonion's, out of date, never as another tool's: `telonion install` replaces it, and keeps a repository's own hook chained beside it.
- The old settings (`pushgate.words`, `pushgate.allowCode`, `pushgate.allowRewrite`, `pushgate.checkCommits`), variables (`$PUSHGATE_WORDS`, `PUSHGATE_ALLOW_REWRITE`), and files (`~/.config/pushgate/words.txt`, `.git/info/pushgate-words`) are read wherever the new ones are not set.
- `telonion install` (or `telonion install --update`, which adds no commit check) moves a repository over: its hooks, its own word list (renamed, never read aloud), and its own `pushgate.*` settings, when it has no `telonion.*` ones yet. `telonion template` (or `telonion template --update`) moves the template folder Push Gate made to `~/.config/telonion/template`. `telonion status` names a repository that still keeps the old names.

## What it does not do

- Git checks added text and the readable UTF-8 spans of changed opaque blobs, both staged and committed. It does not render media or unpack documents. Unreadable portions still require file approval at release destinations. An LFS pointer is not its payload.
- A submodule pointer names a commit in another repository, which needs its own inspection. The live preview does not recurse into submodules. A release push that adds or updates a submodule pointer is held; `telonion approve` cannot clear it.
- A hook guards against accidents, not intent: `git push --no-verify` and `git commit --no-verify` skip it.
- The commit check runs when `git commit` makes a commit; when `git merge` makes one, only its message is read. A commit that another command makes, such as `git rebase`, `git cherry-pick`, or `git am`, may not be read until the push, which reads every commit.
- It finds a credential by its fixed format. A password with no format of its own is found only on a line that gives a long, whitespace-free value to a secret name such as `password`, `client_secret`, or `token`; the name can use snake, kebab, dotted, capitalized compound, or compact uppercase forms, and the value can be quoted or unquoted.
