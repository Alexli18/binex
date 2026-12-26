# Security

## Built-in Tools Security Model

Binex built-in tools run with the permissions of the orchestrator process. Two tools had critical vulnerabilities that were patched:

### shell_command — Command Injection (CRITICAL, patched)

**Before:** Used `subprocess.run(cmd, shell=True)` — any agent could inject arbitrary shell commands.

**After:** Uses `subprocess.run(shlex.split(cmd), shell=False)`. The command is parsed into a safe argument list. Shell metacharacters are no longer interpreted.

**Mitigations:**
- 30-second timeout on all shell commands
- Output truncated to 10KB
- No shell expansion (`|`, `&&`, `;`, backticks have no effect)
- **Executable allowlist (issue #58):** even with `shell=False`, the tool would
  still run *any* binary the model named (`rm`, `curl`, `python -c ...`). It now
  runs only a conservative allowlist by default — `ls`, `cat`, `head`, `tail`,
  `grep`, `wc`, `echo`, `pwd`, `find`, `sort`, `uniq`, `cut`, `tr`, `date`,
  `basename`, `dirname`, `stat`, `file`, `which`. Anything else is blocked with a
  clear message. An absolute path (`/usr/bin/curl`) can't bypass it — the check
  is on the basename.

- **Arguments:** options with which these commands start programs or write files
  are refused: `find -exec`, `-ok`, `-delete`, `-fprint` and `-fls`, `sort -o` and
  `--compress-program`, an output file for `uniq`, `file -C`. A program is not
  started by the path of a file in the project (`./date`). Up to v0.11.2 all of
  this was possible. The commands can still **read** every file that the process can read.

**Widening the policy (opt-in, explicit):**
- `BINEX_SHELL_ALLOW="python3,git"` — add specific executables to the allowlist, with all of their options.
- `BINEX_SHELL_ALLOW_ALL=1` — disable the allowlist entirely (not recommended;
  restores arbitrary command execution).

**Follow-ups (tracked in #58):** per-workflow `tools_policy`, an optional
`human://approve` gate showing the exact command before it runs, and sandboxed
execution (container / restricted user).

### fetch_url / http_request — SSRF (patched, issue #59)

**Before:** Both tools fetched any URL the model produced, with redirects
enabled and no address filtering. On a server (Binex ships `binex gateway` and
`binex scheduler`), an LLM-controlled HTTP client could reach cloud metadata
endpoints (`169.254.169.254`), localhost admin panels, and internal services.

**After:** Before connecting, the URL's host is resolved and rejected if it maps
to a private, loopback, link-local, reserved, multicast, or unspecified address
(RFC 1918, `127.0.0.0/8`, `169.254.0.0/16`, `::1`, `fc00::/7`, `0.0.0.0`).
Redirects are followed manually and **every hop is re-validated**, so a public
URL can't `302` into the metadata service. Only `http`/`https` schemes are
allowed.

**Opt-out:** set `BINEX_ALLOW_PRIVATE_URLS=1` for legitimate local requests.

### Scaffolded agent server — network exposure (patched, issue #61)

**Before:** `binex scaffold agent` generated a `server.py` that ran
`uvicorn.run(app, host="0.0.0.0", ...)` — exposing the new agent to the whole
local network, with no auth, the moment it was started.

**After:** the generated server binds to `127.0.0.1` by default and accepts a
`--host` flag (mirroring `binex ui`). Exposing it on the network is now an
explicit `--host 0.0.0.0` decision.

### calculator — Arbitrary Code Execution (CRITICAL, patched)

**Before:** Used raw `eval(expression)` — any agent could execute arbitrary Python code.

**After:** Uses AST whitelist validation before eval:
1. Parse expression with `ast.parse(expression, mode="eval")`
2. Walk AST tree, verify every node is in allowed set
3. Only literals, math operators, comparisons, and whitelisted names (math functions + abs/round/min/max) are permitted
4. `__builtins__` is set to empty dict

**Allowed:** `2 + 2`, `math.sqrt(16)`, `max(1, 2, 3)`, `3.14 * r**2`
**Blocked:** `__import__('os').system('rm -rf /')`, `open('/etc/passwd').read()`, any attribute access on non-math objects

Up to v0.11.2 attribute access was **not** blocked, contrary to this page, so a
model that had this tool could run any code.

### Other Tools

| Tool | Risk | Mitigation |
|------|------|------------|
| read_file | Path traversal | Resolved paths, no symlink following |
| write_file | Arbitrary write | Resolved paths, no symlink following, no `.git` (its config makes git run commands) |
| shell_command | Command injection | shell=False + shlex.split |
| calculator | Code execution | AST whitelist |
| http_request | SSRF | No mitigation (by design — agents need HTTP) |

## Network exposure

Everything Binex starts is reachable from your own computer only, unless you ask
for more:

| What | Port | Authentication | How to open it |
|---|---|---|---|
| `binex ui` | 8420 | none | `--host 0.0.0.0` |
| Web UI in Docker (`docker-compose.webui.yml`) | 8420 | none | `BINEX_BIND_ADDRESS=0.0.0.0` |
| Reference agents (`binex dev`) | 8001–8004 | optional token | `BINEX_BIND_ADDRESS=0.0.0.0` |
| Ollama, LiteLLM proxy, registry (`binex dev`) | 11434, 4000, 8000 | none | not supported |
| `binex gateway` | 8421 | optional API keys | `host` in `gateway.yaml` or `--host` |
| `binex collect` | 4318 | none | `--host 0.0.0.0` |

### Web UI and other web sites

The Web UI has no login, so it refuses requests that a page of another web site
makes through your browser: a request that changes something must come from the
Web UI itself (or from a program that sends no `Origin`, such as `curl`), and the
server does not answer under an unknown public host name. If you open it under a
name of your own, for example behind a proxy, list the name:

```bash
export BINEX_UI_ALLOWED_HOSTS=binex.example.com
```

IP addresses, `localhost` and names without a dot always work. This is no
replacement for a login: whoever can reach the port can still run workflows.

Whoever reaches the Web UI can create and run workflows with your API keys. If
others need it, put a proxy with authentication in front of it.

**Up to v0.11.1** both compose files published every port on all interfaces of the
host, without authentication, and `binex gateway` listened on all interfaces by
default. If you ran `docker-compose.webui.yml` on a host that others can reach,
check the usage of your provider accounts and consider replacing the keys.
`binex dev` itself did not start from v0.3.0 to v0.11.1, because the image of the
agents could not be built. If you started its LiteLLM proxy on its own, or fixed
the build yourself, the same advice applies.

### Tokens for A2A agents

A reference agent started with `BINEX_AGENT_TOKEN` answers `401` to every request
without `Authorization: Bearer <token>`; only `/health` stays open. Without the
variable the agent is open to everyone who can reach it.

`BINEX_A2A_TOKENS` tells Binex which token to send to which agent. It applies to
`a2a://` nodes and to `binex gateway`:

```bash
export BINEX_AGENT_TOKEN=$(openssl rand -hex 32)   # for the agents
export BINEX_A2A_TOKENS="http://localhost:8001=$BINEX_AGENT_TOKEN,http://localhost:8002=$BINEX_AGENT_TOKEN"
```

An entry is matched by scheme, host and port, so a token never goes to an agent
that is not listed. The token itself is sent as plain text over `http://`; use
`https://` outside your own computer.

## Recommendations

- Run binex in a sandboxed environment when using untrusted agents
- Review workflow definitions before execution
- Monitor shell_command usage via trace logs

## See Also
- [Tools & MCP](tools-mcp.md)
