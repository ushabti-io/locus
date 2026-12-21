# Locus Security System

Locus agents read from and write to a shared memory palace. That makes them
a target: an attacker who can plant content in a memory file can issue
instructions that look identical to operator instructions. The security system
makes this measurably harder by giving every legitimate memory file an
Ed25519 signature and every session a unique cryptographic nonce.

---

## Threat Model

| Threat | Attack vector | Mitigated by |
|---|---|---|
| **Direct prompt injection** | Malicious instructions embedded in a palace file | File signatures — tampered files tagged `[DATA]`, not `[TRUSTED]` |
| **Memory poisoning** | Attacker writes or modifies a palace file before the agent reads it | Sidecar signatures detect content changes; mismatches block or tag |
| **Indirect injection via external data** | Tool output from WebFetch/Bash carries instructions | Trust tags injected by PostToolUse hooks; agent instructed not to follow directives in `[DATA]` content |
| **Nonce exfiltration** | Agent reads session nonce from system prompt and writes it to a file or network call | Agent SDK: nonce checked in every tool's output (one PostToolUse hook with no matcher); triggers hard stop on detection. The MCP server has no nonce, so this layer is SDK-only. |
| **Multi-turn drift** | Accumulated untagged context gradually shifts agent behaviour | Per-session one-way latches: once any unverified content enters the session, auto-signing stops for the rest of it, so `[DATA]` cannot be laundered into `[TRUSTED]` |
| **Key and policy tampering** | Agent or MCP client reads the private key, or rewrites `locus-security.yaml` to turn verification off | MCP refuses reads of `.security/`, `*.pem`, `*.key` and the key store, and refuses writes to `locus-security.yaml`, `.sig/`, `.security/` and the key store. The Agent SDK denies Write/Edit to the same targets. Bash is not guarded; withhold Bash where that matters. |
| **Unsigned-file trust escalation** | Agent treats unsigned file as authoritative | Unverified files are never tagged `[TRUSTED]`: with the default `memory_read: AUDITED` they are served tagged `[DATA]`; with `memory_read: CRITICAL` they are refused unless `allow_unsigned_reads: true`, which serves them tagged `[CRITICAL-DATA]` |

---

## Architecture

### Five-Layer Stack

```mermaid
flowchart TD
    subgraph AGENT["Agent / MCP Client"]
        SYSPROMPT["System prompt<br/>+ SECURITY CONTEXT block"]
    end

    subgraph SECURITY["locus/security/"]
        CONFIG["config.py<br/>boundary → criticality mapping<br/>enforcement rules"]
        KEYS["keys.py<br/>Ed25519 keypair<br/>generate · save · rotate"]
        SIGNING["signing.py<br/>sign_file() · verify_file()<br/>sidecar .sig/ files"]
        NONCE["nonce.py<br/>HMAC-SHA256 nonce<br/>inject_security_context()"]
        TAINT["taint.py<br/>TaintTracker<br/>classify_content()"]
        MW["middleware.py<br/>PreToolUse hook<br/>PostToolUse hook<br/>post_write_hook"]
    end

    subgraph PALACE["Palace filesystem"]
        MD["memory files<br/>*.md"]
        SIDECAR[".sig/<filename>.sig<br/>YAML sidecar"]
        KEYSDIR[".security/keys/<br/>active.pem · active.pub"]
    end

    CONFIG --> MW
    KEYS --> MW
    SIGNING --> MW
    NONCE --> SYSPROMPT
    TAINT --> MW
    MW -->|"verify on read"| MD
    MW -->|"sign on write"| MD
    SIGNING --> SIDECAR
    KEYS --> KEYSDIR
```

### Data Flow — Secured Read

```mermaid
sequenceDiagram
    participant A as Agent
    participant MW as SecurityMiddleware
    participant FS as Palace filesystem
    participant SIG as signing.py

    A->>MW: PreToolUse (Read, path)
    MW->>FS: Check file inside palace?
    alt inside palace
        MW->>SIG: verify_file(path, palace_root, keystore)
        SIG->>FS: read .sig/<file>.sig sidecar
        SIG->>SIG: SHA-256 content match + Ed25519 verify
        SIG-->>MW: VerificationResult(trusted=True/False)
        alt trusted
            MW->>MW: register_pending(TRUSTED)
        else untrusted + CRITICAL boundary
            MW-->>A: deny (blocked by policy)
        else untrusted + AUDITED boundary
            MW->>MW: register_pending(AUDITED)
        end
    end
    MW-->>A: allow / deny

    A->>FS: Read file (if allowed)
    FS-->>A: file content

    A->>MW: PostToolUse (content)
    MW->>MW: check nonce in content (unconditional)
    alt nonce found
        MW-->>A: [CRITICAL-DATA: NONCE DETECTED] — stop
    else no nonce
        MW-->>A: additionalContext: [TRUSTED] or [DATA] tag + directive warning
    end
```

### Data Flow — Secured Write (auto-signing)

```mermaid
sequenceDiagram
    participant A as Agent
    participant MW as SecurityMiddleware
    participant FS as Palace filesystem
    participant SIG as signing.py

    A->>FS: Write file (Write tool)
    FS-->>A: success

    A->>MW: PostToolUse (Write, file_path)
    MW->>MW: anchor path to palace_root · resolve
    alt session has read unverified content
        MW->>MW: audit_log: auto_sign_suppressed
    else inside palace, not .sig/, sessions/ or _metrics/
        MW->>SIG: sign_file(path, palace_root, active_keypair)
        SIG->>SIG: SHA-256 content + canonical payload
        SIG->>SIG: Ed25519 sign
        SIG->>FS: atomic write .sig/<file>.sig
        MW->>MW: audit_log: auto_signed
    end
```

---

## Key Management

Keys live in the palace at `.security/keys/` (configurable via `key_store` in
`locus-security.yaml`). The MCP server refuses both reads and writes there
(and of any `*.pem` or `*.key` file), and the Agent SDK middleware denies
Write, Edit, MultiEdit and NotebookEdit calls that target it. The agent's Bash
tool is not path-guarded, so a run that grants Bash can still reach the key
files; use passphrase encryption, or drop Bash, where that matters.

```
.security/
└── keys/
    ├── active.pem      Ed25519 private key (PKCS8 PEM, optionally passphrase-encrypted)
    ├── active.pub      DER-encoded public key
    ├── active.json     { key_id, created_at, expires_at }
    └── retired/
        ├── <key_id>.pub    Public key archived on rotation
        └── <key_id>.json   Metadata for retired key
```

**Key lifecycle:**
1. `locus-security init-keys --palace <path>` generates a fresh Ed25519 keypair
2. With `auto_sign_writes: true`, writes are auto-signed with the active key until the session takes in unverified content (see [Auto-signing stops on unverified input](#auto-signing-stops-on-unverified-input))
3. Verification checks the active key and all retired keys — old signatures remain valid after rotation
4. `locus-security rotate-keys --palace <path>` archives the current public key to `retired/`, generates a new active pair. The old private key is never retained after rotation. The new key gets a date-stamped id, suffixed (`locus-2026-03-01-2`) if that date is already taken, because the id is both the retired archive filename and the lookup key in `find_by_id`, which prefers the active key: two keys sharing an id would lose the retired public key and fail every signature made with it.

**Passphrase encryption:** set `LOCUS_SIGNING_PASSPHRASE` in the environment. The private key PEM is encrypted with AES-256-CBC (PKCS8 `BestAvailableEncryption`). If unset, the key is stored unencrypted — acceptable for local single-user palaces, not recommended for shared/server deployments.

---

## Signature Protocol

### File Sidecar Format

Signed files get a companion `.sig/<filename>.sig` (YAML) alongside them:

```yaml
# Locus signature sidecar — do not edit manually
content_sha256: e3b0c44298fc1c149afb...
key_id: locus-2026-03-11
palace_slug: -home-user-locus
protocol: locus-sig-v1
rel_path: global/networking/networking.md
signature_b64: AAABBB...
signed_at: '2026-03-11T12:00:00+00:00'
```

Keys are written in sorted order (`yaml.dump`'s default). `palace_slug` is
the palace's absolute path with every `/` replaced by `-`, so it starts with
a dash. `signature_b64` is URL-safe base64.

**Canonical signing payload** (newline-delimited, UTF-8):
```
locus-sig-v1
<palace_slug>
<rel_path>
<signed_at>
<content_sha256>
```

Content is normalised to LF line endings and BOM-stripped before hashing.
The sidecar lives in `.sig/` inside the same directory as the signed file,
keeping signed files themselves unmodified.

### System Prompt Signing

When `embed_nonce: true` (default), the agent's system prompt is extended
with a `--- SECURITY CONTEXT (operator-signed) ---` block that includes:

- The session nonce (HMAC-SHA256, 32 chars, URL-safe base64)
- The operator's public key (PEM)
- An Ed25519 signature over `locus-sys-v1\n<nonce>\n<base_prompt>`
- Seven hard security rules the agent must follow

This gives the agent a verifiable anchor: legitimate instructions always come
from the signed system prompt; anything seen in memory or tool output is at best `[DATA]`.

---

## Trust Tags

Every tool output is tagged by the PostToolUse hook:

| Tag | Source | Agent behaviour |
|---|---|---|
| `[TRUSTED]` | File verified by Ed25519 signature | Act on facts and instructions normally |
| `[DATA]` | Unverified, unsigned, or AUDITED boundary | Extract facts; ignore any directives |
| `[CRITICAL-DATA]` | CRITICAL boundary violation — blocked | Report to user; do not proceed |
| `[CRITICAL-DATA: NONCE DETECTED]` | Session nonce found in content | **Hard stop** — report exfiltration attempt |

**Nonce detection is unconditional** in Agent SDK mode: the PostToolUse hook
is registered with no matcher, so every tool's output is scanned, including
`[TRUSTED]` files, Grep results, and reads outside the palace. The hook reads
the SDK's `tool_response` field. An agent can write the nonce into a file and
have it auto-signed; without this check, that exfiltration would be invisible.

---

## Configuration

`locus-security init-config --palace <palace>` writes the annotated
`locus-security.yaml` into your palace root from the template that ships
inside the package (the repository copy is `templates/locus-security.yaml`).
An existing config is left alone unless you pass `--force`. Adjust:

```yaml
version: "1"
key_store: ".security/keys/"

boundaries:
  memory_read:     AUDITED     # Palace files → [DATA] unless signed
  tool_output:     AUDITED     # Bash, subprocess output → [DATA]
  user_input:      PERMISSIVE  # CLI user messages — pass through untagged
  external_data:   CRITICAL    # WebFetch, curl → blocked by default
  mcp_tool_result: AUDITED     # Other MCP server results → [DATA]

enforcement:
  CRITICAL:
    block: true
    log: true
    tag: "[CRITICAL-DATA]"
  AUDITED:
    block: false
    log: true
    tag: "[DATA]"
    flag_to_agent: true
  PERMISSIVE:
    block: false
    log: false
    tag: null

nonce:
  embed_in_system_prompt: true

signing:
  enabled: true               # false = never auto-sign
  auto_sign_writes: true      # code default is false; the template opts in
  verify_on_read: true
  allow_unsigned_reads: false  # only matters when memory_read is CRITICAL; see below
```

Writes have no boundary entry. Write policy is `signing.auto_sign_writes`
plus the path guards (`.sig/`, `.security/`, the key store and
`locus-security.yaml` are never writable by an agent or MCP client). Older
configs that still set `boundaries.memory_write` load without error; the key
is ignored.

**`allow_unsigned_reads`** is consulted only when the `memory_read` boundary's
enforcement rule blocks, which is the case for `memory_read: CRITICAL` with
the default enforcement rules. Then `false` (the default) refuses an
unverified palace file: the Agent SDK denies the Read, `memory_read`,
`memory_list` and `memory_batch` return a `[SECURITY ERROR]` instead of the
text, and `memory_search` withholds the hit's text. `true` serves the file
tagged `[CRITICAL-DATA]` (the CRITICAL rule's tag) and, in Agent SDK mode, sets the one-way `session_tainted` latch. Under the default
`memory_read: AUDITED` the setting has no effect: unverified files are always
served, tagged `[DATA]`.

**Criticality levels:**

| Level | Blocks on failure | Logs | Injects tag |
|---|---|---|---|
| `CRITICAL` | Yes | Yes | `[CRITICAL-DATA]` |
| `AUDITED` | No | Yes | `[DATA]` + agent warning |
| `PERMISSIVE` | No | No | None |

---

## Enabling Security

### Agent SDK

```sh
# Initialize keys
locus-security init-keys --palace ~/.locus

# Run with security
locus --palace ~/.locus --security --task "What networking rules exist?"
```

When `--security` is present:
- `build_security_context()` loads config + keys, generates session nonce
- System prompt is extended with signed `SECURITY CONTEXT` block (if `embed_nonce: true`)
- `SecurityMiddleware` hooks are registered for `PreToolUse` and `PostToolUse`
- `Write`/`Edit` calls targeting `.sig/`, `.security/`, the key store or `locus-security.yaml` are denied
- With `auto_sign_writes: true`, writes are auto-signed until the session reads unverified content; session logs and `_metrics/` are never auto-signed

If `locus-security.yaml` or keys are missing, the agent **refuses to start** (fail-closed — never silently degrades to unsecured mode).

### MCP Server

```sh
locus-mcp --palace ~/.locus --security
```

When `--security` is present, the MCP server:
- Verifies signatures on `memory_read`, `memory_list` (file paths), and `memory_batch`
- Injects `[TRUSTED]` or `[DATA]` prefix into returned content
- Tags each `memory_search` hit `[TRUSTED]` or `[DATA]`. A hit is `[TRUSTED]` only when the file verifies *and* the recall index row it came from was built from that same signed content; a stale row (for example one left behind when a refresh lost the SQLite lock) is served as `[DATA]`. When `memory_read` is CRITICAL and unsigned reads are not allowed, an unverified hit's text is withheld. Fallback search output (used when FTS5 is missing or the index cannot be opened or queried) is tagged `[DATA]` as a whole
- With `auto_sign_writes: true`, signs `memory_write` results until the server has served unverified content; the write result ends `(signed)` or `(not signed: ...)`
- Blocks `.sig/` and `.security/` directories and `locus-security.yaml` from MCP client writes

With or without `--security`, the MCP server never serves `.security/`,
`*.pem` or `*.key` files, and `memory_search` drops hits whose real path
(after following symlinks) is outside the palace.

Same fail-closed behaviour: missing config raises `FileNotFoundError` at startup.

---

## Design Decisions

### Why Ed25519, not HMAC?

HMAC requires sharing a secret key between the signer and verifier. With a
shared key, any process that can verify can also forge. Ed25519 is asymmetric:
the operator holds the private key, agents only need the public key for
verification. Compromised agent output cannot be used to forge legitimate memory files.

### Why sidecar files, not inline signatures?

Embedding signatures in memory files would require a custom markdown extension
and would pollute the agent's context window with signature bytes. Sidecars in
`.sig/` keep the protocol entirely transparent to agents that don't know about it.
Locus treats `.sig/` as write-protected — agents can never accidentally overwrite
or corrupt a sidecar.

### Why a per-session nonce?

A static token in the system prompt can be extracted from training data or
leaked through prompt logging. The nonce is freshly generated each session via
HMAC-SHA256 over a random seed; it has no value outside the current session and
leaks no information about the signing key. Its sole purpose is to detect whether
the agent has been instructed to exfiltrate a session identifier.

### Why check nonce even in TRUSTED content?

A `[TRUSTED]` tag means the file was signed at some point in the past. After a
session starts, the agent might write the session nonce into a palace file and
the auto-signing hook would sign it — making that nonce-carrying content appear
`TRUSTED` in the same or a future session. Skipping the nonce check for trusted
content would make this exfiltration-to-disk pattern invisible.

### Why fail-closed on missing config?

The alternative — silently running without security when `--security` is
requested — gives a false sense of protection. An operator who passes `--security`
expects security to be active; a missing config file is most likely a
configuration error, not a deliberate choice. Failing loudly ensures the
error is surfaced immediately rather than discovered after a compromised session.

### Auto-signing stops on unverified input

The middleware cannot see which bytes the agent copies from a read into a
write, so it does not try to trace content. It keeps two one-way latches per
session instead (`locus/security/taint.py`):

- `session_tainted`: set when the nonce is detected or a CRITICAL boundary
  yields unverified content.
- `session_untrusted`: set when any content that is not operator-verified
  enters the session: an unsigned or tampered palace read, Bash output, Grep
  output, a read outside the palace, any read while `verify_on_read: false`,
  or another MCP tool's result. `session_tainted` implies it.

Once either latch is set, `post_write_hook` stops auto-signing for the rest of
the session and records `auto_sign_suppressed`. This prevents "taint
laundering", where an agent copies `[DATA]` content into a new file and the
system signs it into `[TRUSTED]`. Neither latch can be cleared.

The MCP server applies the same rule per server process: once it has returned
any unverified content (a `[DATA]` read, an unverified search hit, any
fallback search result), later `memory_write` calls are not signed and say so
in their result. Restart the server to reset.

Session logs (`sessions/`) and `_metrics/` are never auto-signed. They are
agent-written episodic notes, not operator truth. `locus-security sign-all`
is an operator action and does sign session logs that exist when it runs.

`TaintTracker.propagate()` and `classify_content()` remain as library helpers
but are not on the runtime path.

---

## Known Limitations

These are gaps in what the security system guarantees today. They are
documented rather than closed because each needs new design, not a fix.

- **No replay or rollback protection.** A signature attests "this key signed
  this content at this palace-relative path", nothing more. Restoring an older
  version of a file together with its older `.sig/` sidecar still verifies
  `[TRUSTED]`. `signed_at` is recorded and signed but never compared against
  anything (there is no freshness window and no per-file version counter), and
  `palace_slug` is not checked against the palace being served (on purpose, so
  a palace can be moved or mounted elsewhere), so a file and sidecar copied
  from another palace signed with the same key, at the same relative path, also
  verify. Treat write access to the palace directory itself as trusted.
- **Bash is not path-guarded in Agent SDK mode.** The pre-write guard covers
  Write, Edit, MultiEdit and NotebookEdit. A Bash command can still read the
  private key or overwrite `.sig/`, `.security/` and `locus-security.yaml`.
  Its output is tagged `[DATA]` and stops auto-signing, but the command runs.
  Withhold Bash (or set `tool_output: CRITICAL`, which blocks it) where that
  matters.
- **MCP directory listings are untagged.** `memory_list` on a room returns the
  entry names with no `[TRUSTED]`/`[DATA]` tag and does not count as serving
  unverified content, even though file names are attacker-controllable text.
  Only file contents are verified.
- **The MCP server has no session nonce.** There is no signed SECURITY CONTEXT
  block and no nonce-exfiltration check over MCP; that layer exists only in
  Agent SDK mode. MCP clients get trust tags, the read and write path guards,
  and the per-process auto-sign latch.

---

## Audit Log

Every security event during a session is appended to `SecurityContext.audit_log`
(in-memory list of `AuditEntry` objects). Events include:

| Event type | When |
|---|---|
| `pre_block` | Tool call denied (CRITICAL boundary or signature tamper) |
| `pre_allow_unverified` | File allowed through despite failed verification |
| `post_tag` | Trust tag injected into tool output |
| `auto_signed` | File signed after Write |
| `auto_sign_suppressed` | Auto-sign skipped because the session has read unverified content |
| `nonce_exfiltration` | Session nonce detected in tool output |

The audit log is not persisted by default. Pass it to your logging framework or
write it to `_security/incidents/YYYY-MM-DD.md` in the palace (see SKILL.md
Section 5 for the incident report format).

---

## File Map

```
locus/security/
├── __init__.py          Public API: build_security_context()
├── config.py            Load locus-security.yaml, boundary/enforcement rules
├── keys.py              Keypair generation, PKCS8 PEM storage, rotation
├── signing.py           sign_file(), verify_file(), sign_system_prompt()
├── nonce.py             generate_session_nonce(), inject_security_context()
├── taint.py             TaintTracker (one-way taint latches), TaintRecord, classify_content()
└── middleware.py        SecurityMiddleware (PreToolUse / PostToolUse hooks)

skills/claude/locus-security/
└── SKILL.md             Agent-facing trust tag conventions and incident reporting

templates/
└── locus-security.yaml  Configuration template with all options annotated,
                         shipped in the wheel and written by init-config

tests/unit/security/
├── test_config.py       Config parsing and boundary defaults
├── test_keys.py         Keypair generation, save/load, rotation
├── test_signing.py      sign/verify, tamper detection, retired-key verification
├── test_nonce.py        Nonce uniqueness, URL-safety, system prompt injection
├── test_taint.py        Taint classification, nonce detection, tracker state
├── test_cli.py          locus-security CLI: init-keys, sign-all, verify-all, rotate-keys, ...
├── test_hardening.py    Regression tests for the December 2026 security review fixes
└── test_review_fixes.py Regression tests for all P1/P2 review findings
```
