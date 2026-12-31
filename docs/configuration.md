# Configuration

> **Experimental:** the web UI and `pyrite serve` are experimental in 0.27.

Pyrite reads `~/.pyrite/config.yaml` (or `$PYRITE_CONFIG_DIR/config.yaml`), then
applies `PYRITE_*` environment variables on top. An environment variable always
wins when it is set. Nothing here is required: a fresh install works with no
config file at all.

Pyrite reads no `.env` file. `PYRITE_*` variables come only from the process's
own environment, as the operator set it: a file found beside a checkout, an
install or the working directory may belong to an untrusted tree, so it is never
a source of operator settings. To keep variables in a file, have
whatever starts Pyrite export them (a shell profile, systemd `EnvironmentFile=`,
Compose `env_file:`).

## Where things live

| Variable | Default | Meaning |
|---|---|---|
| `PYRITE_CONFIG_DIR` | `~/.pyrite` | Directory holding `config.yaml`. When unset, a `.pyrite/config.yaml` found in the current directory or any parent is used instead of `~/.pyrite` — a repo-local registry, so a checkout's `kb/` resolves to that checkout. The index and cloned repos default to this directory too (see below). |
| `PYRITE_DATA_DIR` | `~/.pyrite` | Directory for the index (`index.db`) and cloned repos (`repos/`); overrides `settings.index_path` in `config.yaml`. When set it is also where `config.yaml` is read from, ahead of `PYRITE_CONFIG_DIR`. Set this in containers and point a volume at it. |
| `PYRITE_STATIC_DIR` | `<checkout>/web/dist` | Built web UI to serve at `/`. Needed when the package is installed into site-packages rather than run from a checkout. A relative value is resolved once, at startup, against the working directory of the process that starts the server. |
| `PYRITE_BRANDING_DIR` | built-in | Folder of white-label branding assets (see `deploy/branding-examples/`) |
| `PYRITE_LOG_LEVEL` | `WARNING` (`INFO` for `pyrite serve` and `pyrite-server`) | Level of the log lines on stderr: `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. `-v` (INFO) and `-vv` (DEBUG) on the command line, in any position, beat it. |

A command prints its result and nothing else by default; `-v` or `-vv` (or `PYRITE_LOG_LEVEL`) adds progress lines on stderr, never on stdout. A `-v` that is an option's value, as in `pyrite create -b -v`, is the value; `--` ends the scan.

**Which directory holds `config.yaml`**, first match wins:

1. `PYRITE_DATA_DIR`
2. `PYRITE_CONFIG_DIR`
3. a `.pyrite/config.yaml` in the current directory or a parent
4. `~/.pyrite`

When both `PYRITE_DATA_DIR` and `PYRITE_CONFIG_DIR` are set and resolve to
different directories, Pyrite prints a one-line warning to stderr once per
process naming the directory `config.yaml` was read from and stating that
`PYRITE_CONFIG_DIR` was ignored.

**A relative path in `config.yaml` starts at the directory that holds the
file**, wherever you run Pyrite: a KB's `path`, `settings.index_path`, a
repository's `path` and a subscription's `local_path`. So a repo-local
`.pyrite/config.yaml` names the checkout's `kb/` folder as `../kb`. A path typed
on the command line starts at the working directory.

**A repo-local `.pyrite/config.yaml` (3) is not trusted.** It may have come with
a cloned or downloaded tree, so Pyrite reads only what stays inside that tree:
`knowledge_bases` whose paths resolve inside it (keys `name`, `path`,
`kb_type`, `description`, `read_only`, `shortname` (the prefix of a
cross-KB wikilink, `[[short:id]]`, and nothing else: `-k`, REST `kb` and MCP
`kb_name` take the full name), and `default_role` only
when it is `none`), and `settings.index_path` (inside it), `auto_embed`,
`search_mode` and `summary_length`. (`workspace_path` is never read from any
`config.yaml`.) KBs registered in that tree's index are held to the same rule:
one whose path is outside the tree is not loaded, `pyrite kb add` refuses a
path outside the tree before creating anything, and a `default_role` stored in
the tree's index is ignored unless it is `none`. Under such a config an admin
cannot publish a KB either (`default_role` `read` or `write` is refused):
publishing needs a trusted config. Note that the KB listing (`GET /api/kbs`,
`pyrite kb list`) still shows the `default_role` stored in the index, while
every access decision ignores it. An untrusted config with no `index_path`, or
one whose `index_path` is refused, uses `.pyrite/index.db` inside its own
tree, never your own index; an index your own config publishes KBs from is
only ever used through a trusted config (`~/.pyrite` or `PYRITE_CONFIG_DIR`). Anything else (the
embedding model, editor, AI and server settings, auth, API keys, other
`default_role` values, repositories, subscriptions) is ignored with a warning,
and GitHub credentials are never read from or written to it. When Pyrite saves
such a config (`pyrite kb add` in that tree), it writes back only the KB
registry and the file's own allowed settings -- never credentials or values
that came from the environment -- so any other key in the file is dropped from
it on save. To use a directory's config in full, point `PYRITE_CONFIG_DIR`
at it. The configs `scripts/new-worktree.sh` writes need nothing more.

A local embedding model is named by an absolute path in your own config. A
bare model name that is also a directory under the working directory is
refused, and a model directory whose `modules.json` names code outside
sentence-transformers is not loaded.

**Where the index goes**, first match wins:

1. `$PYRITE_DATA_DIR/index.db`
2. `settings.index_path` in `config.yaml`
3. `index.db` beside the `config.yaml` chosen above — `~/.pyrite/index.db` for a
   default install, `$PYRITE_CONFIG_DIR/index.db` when that is set

Cloned repos follow the same order (`$PYRITE_DATA_DIR/repos`, then `repos/`
beside `config.yaml`). In 0.25.2 and earlier, setting only `PYRITE_CONFIG_DIR` left the
index at `~/.pyrite/index.db`, so a sandboxed run still wrote your real index.

`workspace_path` is neither read from nor written to `config.yaml`, and
`index_path` is written only once Pyrite saves the file. So a hand-written
config under `PYRITE_CONFIG_DIR` or a repo-local `.pyrite/` with no
`index_path` uses that directory for both. To keep the index where it was, add
`index_path: ~/.pyrite/index.db` under `settings:`; otherwise run
`pyrite index sync` to rebuild it in the new place. Clones subscribed under
`~/.pyrite/repos` can be moved into `<config dir>/repos/`.
(`PYRITE_DATA_DIR=~/.pyrite` would keep both, but it also makes `~/.pyrite` the
config directory, above.)

**Pyrite never drops a knowledge base you did not remove.** A save that would
drop a KB `config.yaml` lists fails. The CLI prints one error line naming the
file and the KBs; the REST API returns a generic 409 and logs the details.
The exceptions are commands that remove KBs (`kb remove`, `repo remove`,
ephemeral expiry, unsubscribe), which name what they remove and check before
deleting anything. A `config.yaml` that cannot be parsed is not overwritten
either. Code that means to drop KBs passes `save_config(config, removed=[...])`
or `allow_drop=True`. A write through a symlinked `config.yaml` logs the real
file it changed.

The refusal says which case it is. If `config.yaml` changed since the process
loaded it (for example `pyrite-admin kb add` from a shell while a server runs),
restart the server, or re-run the command, so it reads the current file. If
`config.yaml` cannot be read (it does not parse, is not a mapping, or has an
entry with no name), fix or move it: restarting would only fail to load it.
An entry with a name but no `path` is reported as the first case, though a
restart will fail to load that file too (#405).

Known limits: only the list of knowledge bases is protected. A save from a
process whose config is out of date still overwrites `repositories:` and
`settings` with its own copy, and can bring back a KB another process removed.
There is no lock between two processes saving at the same moment, and a
repository subscribe that is refused at its final save is not rolled back
(unsubscribe it and retry).

The write is not atomic: a crash mid-write can leave a truncated
`config.yaml`. The next save refuses to overwrite it when it cannot be
parsed, and in a few other cases, but most truncations still parse --
including the empty file a crash right after the file is opened leaves -- and
then read as a shorter list of KBs, or none. A command that loads such a file
usually sees only those KBs, with no error (some fail to load with a raw
error instead), and its next save writes the shorter list. A process that
loaded the file before the crash (a running server) usually writes its full
list back on its next save. Keep
a copy of `config.yaml` to restore from.

## Server

| Variable | Default | Meaning |
|---|---|---|
| `PYRITE_HOST` | `127.0.0.1` | Bind address. Containers need `0.0.0.0`. |
| `PYRITE_PORT` | `8088` | Port. When unset, `PORT` is used (platforms such as Railway and Heroku set it). |
| `PYRITE_CORS_ORIGINS` | localhost dev ports | Comma-separated allowed origins; empty items are ignored. A `*` admits every origin and turns off credentialed (cookie) requests from any origin |
| `PYRITE_PUBLISHED_ON_LOOPBACK` | unset | Set to exactly `true` by the bundled `docker-compose.yml`, which publishes the port on `127.0.0.1`. Silences the startup warning for a credential-free wildcard bind, only inside a container and only with auth off. True only while the published address is loopback: remove it when you change `ports:` (including in a `docker-compose.override.yml`). Do not set it by hand elsewhere; outside a container it has no effect |
| `PYRITE_ALLOWED_HOSTS` | unset | Comma-separated extra hostnames a credential-free server answers (see below) |
| `PYRITE_API_KEY` | unset | Single admin API key (legacy single-key mode). Prefer `api_keys` in `config.yaml` — hashed keys with a role each. |
| `PYRITE_MAX_REQUEST_BODY_BYTES` | `33554432` (32 MiB) | The most bytes one request body may carry (`settings.max_request_body_bytes`), on every route: an import upload, a JSON body, an `/mcp` message. A larger body is answered `413` with `code: PAYLOAD_TOO_LARGE` as soon as it passes the limit, before the rest is read, and nothing is written. Must be a positive integer; anything else is refused when the config loads. Raise it if you import files larger than 32 MiB, or split the file. |

`config.yaml`:

```yaml
settings:
  host: 127.0.0.1
  port: 8088
  max_request_body_bytes: 33554432   # 32 MiB, the default
  api_keys:
    - key_hash: "<sha256 of the key>"   # printed by: pyrite-admin api-key create
      role: read          # read | write | admin
      label: "Reader"
```

Generate an entry with `pyrite-admin api-key create --role read --label "Reader"`:
it prints the key once and the `key_hash` to paste here.

### Fixed bounds on untrusted input

These are not settings. Each is a constant chosen above anything a legitimate
KB reaches; a document or request past one is refused with a message that names
the bound.

| Input | Bound | Where |
|---|---|---|
| YAML aliases in one document | No recursive aliases. At most 1,000 aliases and 1,000,000 expanded nodes, measured from parse events before expansion. | `pyrite/utils/yaml.py` (`MAX_YAML_ALIASES`, `MAX_YAML_EXPANDED_NODES`) raises `INVALID_FRONTMATTER`. Imports return `400 PARSE_ERROR`, index sync lists the entry as malformed, and a refused `kb.yaml` gives `KB_CONFIG_INVALID`. |
| YAML nesting depth in one document | 200 nested mappings/sequences (checked iteratively from parse events before `load()` recurses) | `pyrite/utils/yaml.py` (`MAX_YAML_DEPTH`); raises `RecursionError` (`kb.yaml`: `KB_CONFIG_INVALID`; `board.yaml`: `VALIDATION_FAILED`) |
| A page fetched by the web clipper | 5 MiB counted after decoding, memory bounded at every decoding step (one gzip or deflate coding is decoded in 64 KiB steps; a stack of codings, br and zstd are refused), and twice the request timeout in all | `pyrite/services/clipper.py` (`MAX_CLIP_BYTES`); `413 CLIP_TOO_LARGE` |
| Anonymous WebSocket sockets | 100 in all, 5 per client; a client is its IPv4 address or its IPv6 /64 (below) | `pyrite/server/websocket.py`, `pyrite/server/client_key.py` |
| A lookup of an id the index lacks | reads at most 200 files, only those the index is behind on | `pyrite/services/kb_service.py` (`MISS_SCAN_MAX_FILES`) |
| KB health at read tier (REST) | a report is reused while the KB's index is unchanged, for at most 60 seconds | `kb_registry_service.HEALTH_CACHE_SECONDS` |
| QA validate and status (`GET /api/qa/validate`, `GET /api/qa/status`, MCP `kb_qa_validate`, `kb_qa_status`) | a report per readable set is reused while the index of its KBs is unchanged, for at most 60 seconds | `qa_cache.QA_CACHE_SECONDS` |

#### What the clipper checks, and what it does not

Every request the clipper sends, including each redirect hop, is checked first:
the host must resolve only to globally routable addresses (`ip.is_global`;
IPv4-mapped IPv6 is judged as IPv4), and an address the check cannot read is
refused. The check resolves the name and the connection resolves it again, so
this is a check of each hop, not a defence against a name that changes its
answer between the two.

IPv6-only networks that synthesise addresses with DNS64 (the `64:ff9b::/96`
prefix) resolve every IPv4 host to an address the clipper refuses, because the
embedded IPv4 address cannot be judged from the prefix alone; the clipper does
not work from such a network. The same holds for 6to4 (`2002::/16`).

#### Anonymous WebSocket clients behind a reverse proxy

An anonymous client is keyed by the connection's peer address: the IPv4
address, or the IPv6 /64 (the smallest allocation an end site receives, so
rotating addresses inside one allocation stays one client). The same key
limits REST rate. Behind a reverse proxy the peer address is the proxy's, so
all anonymous visitors share one key (5 sockets, and the REST rate limit)
unless the server is run to trust the proxy's forwarding headers (uvicorn's
`--proxy-headers` with `--forwarded-allow-ips`, or `FORWARDED_ALLOW_IPS`, which
rewrite the peer address from `X-Forwarded-For`). Pyrite reads the peer address
the server hands it and no header of its own.

### Importing a large file (the request body limit)

`POST /api/entries/import` (the web UI's import) sends the whole file in one
request, so a file larger than `max_request_body_bytes` (32 MiB by default) is
refused with `413 PAYLOAD_TOO_LARGE`. A big KB's JSON export can be larger. For
a bulk import or a migration, either:

- import from the command line instead: `pyrite import <file> -k <kb>` reads
  the file directly and does not go through the server, so the limit does not
  apply; or
- raise the limit for the import and restart the server, then set it back:

  ```yaml
  settings:
    max_request_body_bytes: 268435456   # 256 MiB, for the migration
  ```

  or `PYRITE_MAX_REQUEST_BODY_BYTES=268435456 pyrite serve`. The server holds
  up to the limit in memory per request, so keep it no larger than the import
  needs; or
- split the file into several smaller ones and import each.

### Allowed hosts and origins (credential-free servers)

These rules apply when a request can change something without a credential:

- auth is disabled and no `api_key` or `api_keys` are configured, so every
  request is admin; or
- auth is enabled with `anonymous_tier: write`, so anonymous visitors can
  write.

In API-key mode (auth disabled, keys configured), a request needs a key. With
auth enabled and no anonymous writes, a request that changes anything needs
a session. Neither mode is affected by these rules, except that the
`Origin` rule below applies in **every** mode to a state-changing request
signed in with the session cookie: a browser attaches that cookie to a form
post from a same-site page (another port on the same host, a sibling
subdomain), so the cookie alone does not show the user meant the request.
A request authenticated with an API key in the `X-API-Key` header is not
affected. In the two credential-free modes the server trusts
the browser less:

- It answers only requests addressed to `localhost`, `127.0.0.1` or `[::1]`,
  to the bind `host` when that is not a wildcard (`0.0.0.0`, `::`), and to any
  name in `allowed_hosts`. A request for any other `Host` gets
  `421 Misdirected Request` and does nothing.
- A state-changing request (`POST`, `PUT`, `PATCH`, `DELETE`) from a browser
  must come from the server's own origin or one listed in `cors_origins`.
  Otherwise it gets `403`. Requests that send no `Origin` or `Referer`, such as
  the CLI, `curl` and agents, are not affected, unless a browser's
  `Sec-Fetch-Site` header says the request came from another site.

These rules cover the whole app, including `/mcp` and `/ws`. If you serve a
credential-free instance under another name, such as a LAN hostname or a reverse
proxy's public name, add that name to `allowed_hosts`. If the web UI is served
from another origin, add the origin to `cors_origins`:

```yaml
settings:
  allowed_hosts: [pyrite.lan]            # or PYRITE_ALLOWED_HOSTS=pyrite.lan
  cors_origins: ["http://pyrite.lan:8088"]
```

`pyrite serve --host <addr>` adds `<addr>` automatically. The Vite dev server
(`npm run dev` on port 5173) is already in the default `cors_origins`. If you
run it on another port, add `http://localhost:<port>`.

**Web development with auth enabled.** The Vite proxy (`changeOrigin: true`)
rewrites `Host` but keeps the browser's `Origin`, so every signed-in write is
checked against `cors_origins`. If `npm run dev` gets `403 Cross-origin
request refused` on writes (a non-default Vite port, or a `cors_origins` you
set yourself), start the backend with the Vite origin included:

```bash
PYRITE_CORS_ORIGINS=http://localhost:5173 pyrite serve   # your Vite port; comma-separate several
```

Behind a reverse proxy, the browser sends `Origin: https://<public name>` on
every write, including login, logout and registration. If the proxy rewrites
`Host` to the upstream address (nginx does unless you set
`proxy_set_header Host $host`), that `Origin` no longer matches the server's
own origin and every UI write gets 403. Either keep the public `Host`
(`proxy_set_header Host $host`) and add the public name to `allowed_hosts`, or
add the public origin (`https://<public name>`) to `cors_origins`. This applies
to an auth-disabled instance without API keys, to one with
`anonymous_tier: write`, and to every signed-in write on an auth-enabled
instance.

### Where a network caller may register a KB (`kb_roots`)

Registering a knowledge base by path over the network (`POST /api/kbs`, and
the MCP tool `kb_registry_add` over HTTP; both admin tier) is limited to
folders under the roots listed in `settings.kb_roots`. **The default is empty:
no network caller may register a path until you list roots**, so the web UI's
"create knowledge base" answers 403 until `kb_roots` is set. The local
operator registers any path: `pyrite kb add`, `pyrite-admin`, and `pyrite mcp`
over stdio.

```yaml
settings:
  kb_roots: [/srv/pyrite/kbs, ~/shared-kbs]   # or PYRITE_KB_ROOTS=/srv/pyrite/kbs:~/shared-kbs
```

A KB goes in a folder under a root, not the root itself. Each root must be an
absolute path (`~` is expanded) and is resolved when the configuration loads;
the requested path is resolved too (symbolic links and `..` followed), so
neither a link nor `..` leads outside a root. `PYRITE_KB_ROOTS` separates
roots with the platform's path separator (`:` on Linux and macOS, `;` on
Windows), as `PATH` does. A path outside every root is refused with
`KB_PATH_NOT_ALLOWED` (HTTP 403), whose message names no folder (the operator
tells an admin where KBs may go), and nothing is created. An operator API key
used over the network is held to the roots too: the rule is about where the
request comes from, not its role.

### Git hosts Pyrite may clone from and push to

Every git network operation Pyrite runs contacts only a host in
`git_allowed_hosts`, over `https://` (or over ssh with an operator ssh key, see
[Credentials for network git](#credentials-for-network-git)): the clone and
push of export to repo (`POST /api/kbs/{kb}/export`), the clone of repository
subscribe and fork (`/api/repos/subscribe`, `/api/repos/fork`, `pyrite repo
subscribe|fork`, `pyrite-admin repo subscribe|fork`), the pull of every sync
(`/api/repos/{name}/sync`, `pyrite repo sync`), and the push of a KB's own
repository over the network (`POST /api/kbs/{kb}/push`, the `kb_push` MCP
tool). The CLI is bound by it as well as the server, except for `pyrite kb
push` (below). An unset value means the default on every operation, push
included. The default is GitHub alone:

```yaml
settings:
  git_allowed_hosts: [github.com, git.example.org]   # or PYRITE_GIT_ALLOWED_HOSTS=github.com,git.example.org
```

An entry is a bare hostname, or `host:port` for a URL that names a port;
case and surrounding ASCII spaces are normalised. Hosts are written in ASCII, here,
in `git_credentials` and in a remote's URL: an internationalised name uses its
punycode `xn--` form (`xn--bcher-kva.example`), and a host with any non-ASCII
character is refused. The setting is checked when the
configuration loads: a value that is not a list, or an entry that could never
match a host (a scheme or path, a wildcard, a space, a port outside 1 to
65535, an empty value), is one error naming the setting, the entry and that
fault; the `xn--` form is named only when nothing else is wrong with the entry. `[]` allows no host, and a refusal
then says the setting is empty.

Subscribe and fork work with GitHub repositories only (`https://github.com/<owner>/<repo>`,
nothing after the repository name), so for them the setting can narrow what is
reachable but not add a host; export to repo reaches any host on the list.

A destination that is a local path, a `file://` or `http://` URL, an
`ssh://` or `git@host:` URL whose host has no operator ssh key, a host not on
the list, or a URL with userinfo, a query, a
fragment or `.`/`..` path segments is refused before git runs, with the code
`REMOTE_NOT_ALLOWED` and a message naming this setting. The check is on the
URL git will really contact: a `url.<base>.insteadOf` (or `pushInsteadOf`)
rule in the git configuration of the account Pyrite runs as that turns an
allowed URL into anything the setting does not allow is refused with a message
naming that rule. A sync refuses a subscription whose stored remote is not
allowed (for example an `ssh` remote subscribed before this setting, or a host
since removed from it) the same way.

For these operations git runs with only the https transport (or ssh, for a
host with an operator ssh key), with Git LFS transfers off, without following
HTTP redirects (`-c http.followRedirects=false`), and, for a network caller,
with `http.proxy` set to `git_proxy` or reset to none. A remote that answers
with a redirect (a renamed repository, for instance) is refused with
`REMOTE_REDIRECTED`; use the repository's current URL.

These are generic settings on git's command line. A URL-specific setting in
the repository's own `.git/config` (`http.<url>.followRedirects`,
`http.<url>.proxy`, `remote.<name>.proxy`) ranks above them, and that config
is still read ([ADR-0052](../kb/adrs/0052-a-network-call-borrows-nothing-of-the-server-account-reach-is-decided-where-a.md), "Limits"). What the rule
holds is the host and transport of the URL git is given and the credential
sent with it; a repository whose own config redirects or proxies its own
remote is followed.

Paths these operations create stay inside the directory Pyrite chose: an
export writes nothing through a link in the cloned repository (it is refused
with `UNSAFE_DESTINATION`, and nothing is committed or pushed), and a
subscribed or forked clone lands at `<workspace>/<owner>/<repo>` only when
that path resolves inside the workspace root, and an owner or repository name
beginning with `.` is refused.

**Pushing a KB's own repository** (`POST /api/kbs/{kb}/push`, the `kb_push`
MCP tool, `KBService` publish; admin only) goes to a remote already configured
in the KB's repository; a caller can only name one of those configured
remotes, never a URL or path (anything else is refused as `INVALID_REF`).
Over the network it is held to `git_allowed_hosts` and the transport rule like
every other operation, whoever configured the remote: a push to a remote off
the list is refused with a message naming the setting, before git runs.
**Only `pyrite kb push` at the operator's own terminal is exempt**: it pushes
to whatever remote the operator configured, over any transport, with their own
git setup (ssh agent, credential helpers).

### Credentials for network git

A git command Pyrite runs for a network caller (a REST request, MCP over
HTTP) never uses a credential of the account the server runs as: not its
credential helpers, `~/.netrc`, askpass programs, global or system git config,
ssh agent or `~/.ssh` keys ([ADR-0052](../kb/adrs/0052-a-network-call-borrows-nothing-of-the-server-account-reach-is-decided-where-a.md), N2).
It authenticates with exactly one of these, in order:

1. the caller's own GitHub token (from `pyrite auth github`'s OAuth flow), for
   an `https://` remote on GitHub;
2. a `git_credentials` entry whose scope covers the remote (below): the same
   host, the same transport (a token for `https://`, an `ssh_key` for ssh),
   and, among those, the entry naming the KB first, then the host's unscoped
   one;
3. none: public repositories still clone and pull.

**Which remotes an entry serves.** An entry serves remotes already
configured in a registered KB's repository: the push of a KB
(`POST /api/kbs/{kb}/push`, `kb_push`, publish) and the sync of a subscribed
clone. A URL a caller names (subscribe, fork, export to a repository) gets
only the caller's own token, unless the entry opts in with `url_prefixes`:

```yaml
settings:
  git_credentials:
    - host: github.com
      token_env: PYRITE_GITHUB_PUSH_TOKEN
      # Also serve exports and subscriptions to repositories under these.
      url_prefixes: [https://github.com/our-team/]
```

A prefix is a URL on the entry's own host over its own transport, matched by
whole path segments: `https://github.com/our-team/` covers
`https://github.com/our-team/notes.git`, never
`https://github.com/our-team-x/notes` or `https://github.com/our-team` itself.
A prefix without the trailing `/` (`https://github.com/our-team/notes`) also
covers that one repository. A prefix must name a path: `https://github.com/`
covers nothing and is refused when the configuration loads (omit
`url_prefixes` for an entry that serves only KB remotes). A prefix's path,
and the path of a remote matched against it, must be plain printable ASCII
with no `%`, `\`, `;` or `.`/`..` segment: a prefix that is not is refused
when the configuration loads, with an error naming the setting, and a remote
whose path is not is never under a prefix. Pyrite compares the path exactly as
written and does not normalise it. Write repository paths in plain ASCII. A prefix's
host and user name are ASCII too: a non-ASCII character there is refused at
load with an error saying which part holds it (the host, written in its
`xn--` form, or the user name before the `@`).

```yaml
settings:
  git_allowed_hosts: [github.com, git.example.org]
  git_credentials:
    # A token, read from an environment variable when used.
    - host: github.com
      token_env: PYRITE_GITHUB_PUSH_TOKEN
    # A token in a file, offered only for the push of KB "notes".
    - host: git.example.org
      kb: notes
      token_file: /etc/pyrite/notes-token
      username: oauth2          # optional; the default
    # An ssh key (no passphrase), with the host keys to trust.
    - host: git.example.org
      ssh_key: /etc/pyrite/deploy_key
      known_hosts: /etc/pyrite/known_hosts
```

- `host` is written as in `git_allowed_hosts` (`host` or `host:port`). An
  entry never allows a host: the host must also be on `git_allowed_hosts`.
- Each entry has exactly one of `token_env`, `token_file`, `ssh_key`. Paths
  are absolute (`~` is expanded). A mistake is one error when the
  configuration loads, naming the entry.
- A token reaches git only through Pyrite's inline credential helper, for that
  host alone: never in argv, a remote URL or a file Pyrite writes.
- An ssh remote (`ssh://` or `git@host:path`) is used only for a host whose
  entry is an `ssh_key`. Git then runs `ssh -F /dev/null -i <key> -o
  IdentityFile=none -o IdentitiesOnly=yes -o IdentityAgent=none -o
  UserKnownHostsFile=<known_hosts> -o StrictHostKeyChecking=yes -o
  BatchMode=yes`: no other key, no agent, no ssh config, and an unknown host
  key is refused. A key file that is missing or unreadable when the command
  is built refuses the command (`REMOTE_NOT_ALLOWED`, naming `ssh_key`); it
  never falls back to the account's `~/.ssh` keys.
- An entry with a `kb` serves only that KB's remotes (and URLs under its
  `url_prefixes`); it is never offered to another KB.
- A subscription's own remote counts as configured once it is registered; so
  does the `upstream` remote a fork adds. Both came from a URL a caller named
  when the clone was made, so a sync pulls them with an unscoped entry for
  their host. The gain is slight: a pull reads, and subscribe and fork accept
  only GitHub repository URLs on `git_allowed_hosts`. Scope the entry with
  `kb` if it should not serve them.

**The local CLI ignores `git_credentials`.** Its commands use the operator's
own git setup (credential helpers, ssh agent, netrc) and the token `pyrite auth
github-login` stored, as before. It clones and pulls over `https://` only.

### A proxy for network git

```yaml
settings:
  git_proxy: http://proxy.internal:3128   # or PYRITE_GIT_PROXY
```

The account's proxy variables (`HTTPS_PROXY` and the like) never apply to a
network caller's git or to the GitHub API calls made for it (fork, pull
request, the repository list, identity lookups, GitHub sign-in). Without
`git_proxy` those requests use no proxy; with it, they go through that one.
It is an operator grant: it may carry the proxy's own credential
(`http://user:pass@proxy:3128`). It is checked when the configuration loads
(an `http://` or `https://` URL naming a host). The local CLI keeps its own
environment's proxy. An ssh remote is not proxied.

### The identity of commits made for network callers

```yaml
settings:
  git_identity:
    name: Pyrite
    email: pyrite@example.org
```

Commits Pyrite makes for a network caller (a user's worktree submit, the
admin merge, export to repo, `POST /api/kbs/{kb}/commit`) carry this name and
email, unless the KB's repository sets its own `user.name`/`user.email` in
`.git/config`: the repository's own identity wins, as it would for the
operator's own git (Pyrite writes `git_identity` into its own global git
config, which repository config ranks above). Unset, they carry the
`user.name` and `user.email` of the account's global git config, as before;
**that fallback is removed in 0.28.0**, and Pyrite logs a warning once per
process while it is in use. The operator's own commits at the CLI keep their
own git setup.

### What a network caller's git process gets

Every git process started for a network caller, for a network operation or a
local one (status, log, commit, worktree), gets an environment built from an
allow-list, not the server's environment: `PATH`, `LANG`, `LC_*`, `TZ`,
`TMPDIR`, and the certificate-authority variables `GIT_SSL_CAINFO`,
`GIT_SSL_CAPATH`, `SSL_CERT_FILE`, `SSL_CERT_DIR` (which servers to trust; they
authenticate no one). Pyrite adds its own empty `HOME` and a global git config
that holds only `git_identity` (or the identity fallback above) and the
account's `safe.directory` entries (so a KB on a volume owned by another uid
keeps working). That file is written once per process, when the first network
git command runs: a later change to the account's global config is not seen
until Pyrite restarts. System git
config is not read. Not carried: proxy variables (`HTTPS_PROXY` and the like),
`GIT_SSL_NO_VERIFY`, client certificates (`GIT_SSL_CERT`, `GIT_SSL_KEY`),
`GIT_SSH*`, `SSH_AUTH_SOCK`, provider keys. The repository's own config
(`.git/config`) is still read, except that no credential helper or askpass
program from any config runs.

Requests Pyrite makes to a URL a caller chose (the web clipper, the source-URL
checker) likewise ignore the account's proxy variables and netrc, and so do
its GitHub API calls for a network caller (they use `git_proxy` if set, and
keep the CA-bundle variables `SSL_CERT_FILE`/`SSL_CERT_DIR`, as network git
does). Calls
to the AI provider the operator configured (`ai_provider`, `ai_api_base`) keep
the account's environment: the operator chose that destination.

### Upgrading to 0.26.3: network git

- **A push over REST or MCP to a remote off `git_allowed_hosts` is refused.**
  Add the host (and, for a private repository, a `git_credentials` entry), or
  push from the CLI.
- **A private repository reached over the network needs a `git_credentials`
  entry.** The server account's ssh agent, keys, credential helpers and netrc
  no longer apply to network callers. For an ssh remote, configure an
  `ssh_key` entry with `known_hosts`; for https, a token entry.
- **Set `git_identity`** if worktree submits, merges or exports over the
  network should not rely on the account's global identity (required from
  0.28.0).
- **Signed commits:** commits made for network callers are no longer signed
  through a global `commit.gpgsign`; the global config is not read.
- **Behind a proxy:** network git, the GitHub API calls made for network
  callers and caller-chosen fetches no longer use the account's proxy
  variables. Set `git_proxy` for network git and the GitHub API.
- **An unscoped `git_credentials` entry no longer serves URLs a caller
  names** (subscribe, fork, export): add `url_prefixes` to the entry for the
  repositories it should also serve.
- **The CLI no longer uses `git_credentials`:** it uses your own git setup.
- **A KB repository's own `user.*` now wins over `git_identity`.**

## Authentication (multi-user)

> **Experimental.** Accounts and per-KB permissions are not yet a boundary to rely on between users who should not see each other's data. See [SECURITY.md](../SECURITY.md#multi-user-is-experimental).

| Variable | Default | Meaning |
|---|---|---|
| `PYRITE_AUTH_ENABLED` | `false` | Turn on user accounts and per-KB permissions |
| `PYRITE_AUTH_ANONYMOUS_TIER` | unset | What a request that sends no credential may do when auth is enabled (a key or session cookie that does not verify gets `401` instead, whatever this says): `read`, `write`, or `none` for nothing. Any other value, including `admin`, is refused at startup. It is a ceiling: on each KB the visitor gets the lower of this and the KB's `default_role` (a `default_role: none` KB stays hidden, a `default_role: read` KB stays read-only, and `default_role: write` never lifts a `read` visitor to write). Unset falls back to the API-key role. |
| `PYRITE_AUTH_ALLOW_REGISTRATION` | `true` | Let people create accounts on the web (still closed until an admin exists; see below) |
| `PYRITE_AUTH_LOGIN_RATE_LIMIT` | `20/minute;200/hour` | `/auth/login` attempts per client (`settings.auth.login_rate_limit`) |
| `PYRITE_AUTH_LOGIN_RATE_LIMIT_PER_USERNAME` | `5/minute;30/hour` | Failed `/auth/login` attempts per username (`settings.auth.login_rate_limit_per_username`) |
| `PYRITE_AUTH_REGISTER_RATE_LIMIT` | `5/minute;20/hour` | `/auth/register` attempts per client (`settings.auth.register_rate_limit`) |
| `PYRITE_GITHUB_CLIENT_ID` / `PYRITE_GITHUB_CLIENT_SECRET` | unset | GitHub OAuth login |
| `PYRITE_ENCRYPTION_KEY` | unset | If set, stored GitHub access tokens are encrypted at rest with it. Set it on any shared instance. |

**The first admin comes from the CLI.** With auth enabled, web registration and
GitHub sign-up are refused until an admin exists, and nobody becomes admin by
signing up first. On the server's data directory:

```bash
pyrite-admin user create alice --role admin     # prompts for the password
```

`settings.auth.require_invite_code: true` makes registration need a code an
admin created; the new user gets the code's role. How an admin makes a code is in
[Invite someone](web-ui.md#invite-someone). GitHub sign-up obeys the same
switches: with registration off or needing an invite code, a first GitHub
login creates an account only for a member of the provider's `allowed_orgs` or
of an org in its `org_tier_map`. `pyrite serve` warns at startup when
registration is open, naming the KBs a stranger could read by signing up.

Rate limits use the same syntax as slowapi (`"5/minute"`, several joined by
`;`); an over-limit request gets 429 with `Retry-After`. Know their limits:

- They are counted in memory, per server process, and keyed on the address of
  the connection's peer. Behind a reverse proxy every client arrives from the
  proxy's address and shares one budget; several worker processes each keep
  their own count.
- The per-username limit counts failed logins, so anyone who knows a username
  can lock that account's password login for about a minute.
- An IPv6 client is keyed by its full address, so one host with many
  addresses in its prefix gets a budget per address.

Every REST route that reaches the network or starts git carries a fixed limit.
The `/api/repos` routes are counted per principal: a signed-in user has
one budget whatever address the requests come from, and any other caller (an
API key, auth off) is keyed by address as above. Subscribe, fork, sync and pull
request allow 5 a minute, the GitHub repository listing 10, unsubscribe 30, and
the repository reads 100. `/auth/github` and `/auth/github/connect` allow 20 a
minute per client, `/auth/github/callback` allows 10 a minute per client, and
`/auth/github/status` 30. A route registered without a limit fails
`tests/test_network_routes_are_rate_limited.py`.

**What a self-registered user can read.** Someone who signs up without an
invite code (or through GitHub without an `allowed_orgs` or `org_tier_map`
match) can read, and never write, KBs whose `default_role` is set to `read` or
`write`, plus whatever an admin grants them per KB. A KB with no `default_role`
stays closed to them. Users an operator created or vetted -- the CLI, an invite
code, an org rule -- keep the old rule: their global role applies to every KB
without a `default_role`. Changing a user's role does not change this; an
admin grants or removes it explicitly, for now only through the role API
(`"global_access": true|false` in `PUT /auth/users/{id}/role`; `GET
/auth/users` shows each user's value). Users inserted by the
`deploy/*/create-user.py` scripts (since replaced by `pyrite-admin user
create`) get public-KB access only until an admin grants it. Migration v26 marks every user that existed before it with global
access; its rollback is a no-op, so rolling back and migrating up again grants
global access to every user present at that time, self-registered ones
included. To share a KB with every signed-in user,
set its `default_role` to `read` (which also opens it to anonymous readers, below),
or grant it per user.

**A credential that does not verify is refused, never anonymous.** With auth
enabled, a wrong, empty, expired or revoked key or session cookie gets `401`
on REST, `/mcp` and the live-update socket, whatever `anonymous_tier` says.
Two consequences, both accepted with #1754 (details in
[REST API](rest-api.md#authenticate)): a request carrying a Bearer token is
judged by that token alone, so a token a reverse proxy adds for itself is
refused even next to a valid `X-API-Key`; and two instances on one host share
the `pyrite_session` cookie name, so signing in to one can clear the other's
session cookie and sign the user out there. Give each instance its own host
name.

Per-KB access: each KB in `config.yaml` may carry `default_role: read` (public
to any authenticated user), `write`, or `none` (private: explicit grants only).
Grants are managed over the REST API by an admin
(`GET`/`POST /api/kbs/{name}/permissions`) or in the web UI's KB settings; there
is no CLI command for them yet.

**`default_role: read` also opens the KB to anyone, signed in or not.**
Such a KB is readable by an anonymous visitor over REST and the web app,
whatever the auth settings are. An instance has no crawlable surface: the
built-in `/site` renderer, its sitemap and `/robots.txt` were removed in
#953. To make a KB crawlable, build a static site from its files with Hugo
or Astro and deploy that on its own.

### Where a user's write lands (`landing`)

Each KB in `config.yaml` may carry `landing` (ADR-0044):

```yaml
knowledge_bases:
  - name: field-notes
    path: ~/kbs/field-notes
    landing: review      # canonical (the default) or review
```

| `landing` | A signed-in user's write | The operator's write |
|---|---|---|
| `canonical` (default) | lands on the KB's own files | lands on the KB's own files |
| `review` | lands in that user's change set (today a per-user git worktree beside the repository, `.pyrite-worktrees/<user>`), reaching the KB's files only by review | lands on the KB's own files |

- The operator is the CLI, stdio MCP, an operator API key and a signed-in
  global admin. Everyone else is a user.
- The rule is the same on every surface: every REST write route and every MCP
  tool, core and plugin.
- On a `review` KB a write that cannot reach a change set is refused with
  `LANDING_REFUSED`, and nothing is written: for example, the KB is not in a
  git repository, or the writer is the anonymous visitor (`anonymous_tier:
  write`), who has no change set. It never falls back to the KB's own files.
- Claims and task status follow the rule, so on a `review` KB a claim is the
  claimer's own until it merges. Keep a KB where agents coordinate (tasks,
  claims) `canonical`.
- Only the operator's config file sets `landing`. `kb.yaml`, the index and an
  untrusted repo-local config cannot: the last is ignored with a warning, and
  that KB lands canonical. An ephemeral KB is always canonical. A value other
  than `canonical` or `review`, an empty one included, stops the load.
- Before 0.26.0 the four REST entry routes sent a non-admin's write to a
  per-user worktree on every KB. An operator who relied on that sets
  `landing: review` on those KBs.

### A read-only KB (`read_only: true`)

A KB marked `read_only` (in the registry `knowledge_bases[].read_only` or in
the KB's `kb.yaml`) takes no write to its files, from any surface and any
caller, the local operator included. `kb.yaml` can only add the restriction: if
the registry sets `read_only: true`, `read_only: false` in `kb.yaml` never
lifts it; if either says `true`, the KB is read-only. Refused, with `KB_READ_ONLY`:

- every entry write (create, update, delete, rename, link, import), through
  REST, MCP and the CLI;
- every MCP tool above the read tier that names the KB, write and admin,
  core and plugin. The exceptions write no file of the KB: `kb_index_sync`,
  and `kb_manage`'s `discover`, `validate` and `show_schema`;
- schema edits (`kb_manage` `add_type`, `remove_type`, `set_schema`) and
  `pyrite schema migrate` (a `--dry-run` still reports);
- `kb_commit`, `kb_push` and their REST and CLI forms;
- `pyrite ids pin` (a `--dry-run` still plans), `pyrite sw migrate-standards
  --apply` (each entry of a read-only KB is skipped and said so) and
  `pyrite readme --write`;
- a change set for the KB: a user's worktree is neither made nor reopened
  for it (so a granted user's write to a read-only `landing: review` KB is
  refused before any branch, worktree or record exists), a worktree
  submission (`POST /api/worktree/submit`) is refused before anything is
  staged or recorded, and so is the admin merge of a change set into the KB
  (`POST /api/admin/merge-queue/{user}/merge`). A worktree made before the KB
  was marked read-only can still be reset, deleted, or its submission
  rejected: each only discards the user's own unmerged work.

Reading, searching, indexing and exporting a read-only KB are unchanged. A
link stored in a writable KB may point into a read-only one. To change a
read-only KB, clear `read_only` first, or use git and an editor directly.

### The web app's Content-Security-Policy

Every response that is not the API's (the web UI's page and files,
`/branding` files, and their 404s, redirects and refusals) carries this
policy and `X-Content-Type-Options: nosniff`. `/branding` files add
`sandbox`; the web UI's page adds the build's own script hash. A file served
from the web UI's bundle is the one that was checked to lie inside it.

The web app's pages are served with a strict policy (`script-src 'self'` plus
the build's own bootstrap hash, no other inline scripts). If a reverse proxy
injects a script into those pages, such as an analytics snippet, the browser
blocks it until you allow it:

| Variable | Default | Meaning |
|---|---|---|
| `PYRITE_SITE_CSP_EXTRA` | unset | Extra sources in CSP syntax, appended to the built-in policy. Sources go on the directive with the same name; a directive the policy lacks is added. A malformed directive is ignored and logged. |

```yaml
settings:
  # A proxy that injects <script src="https://plausible.io/..."> plus a small
  # inline init script: allow the host, and the inline script by its hash
  # (the browser console's CSP error prints the hash to use).
  site_csp_extra: "script-src https://plausible.io 'sha256-<hash>'; connect-src https://plausible.io"
```

Prefer a hash to `'unsafe-inline'` in `script-src`: `'unsafe-inline'` would
let a script planted in KB content run too.

Limits on what the setting can do:

- `object-src` and `base-uri` cannot be extended. A directive that tries is
  ignored, and a warning is logged.
- Adding `'unsafe-inline'`, `'unsafe-eval'` or `*` to `script-src` or
  `default-src` is applied, but logs a warning (on the first request), because it lets
  script in KB content run in the app.
- A directive with no value, such as `upgrade-insecure-requests`, is added
  as is.
- A malformed directive is ignored and logged. That includes a bad name and
  a source that contains `,` or a control character.

## Search and embeddings

| Variable | Default | Meaning |
|---|---|---|
| `PYRITE_SEARCH_MODE` | `keyword` | Default search mode: `keyword`, `semantic`, `hybrid` |
| `PYRITE_AUTO_EMBED` | `true` | Queue entries for embedding on write. Writes return without loading the model or waiting for vectors. Set `0` or `false` to stop adding new work. Run `pyrite index embed` to backfill later. |
| `PYRITE_PREWARM_EMBEDDINGS` | `false` | Load the embedding model at server startup even when the queue is empty. The server checks for pending entries and drains the queue at startup with either setting. |
| `PYRITE_POSTGRES_EXPERIMENTAL_ACK` | unset | `1`/`true`/`yes` silences the once-per-process notice that the Postgres backend is experimental (#718). Shown by default. |
| `PYRITE_POSTGRES_ALLOW_NEW_INSTANCE` | unset | `1`/`true`/`yes` lets Postgres startup create a new, empty instance in the connection's own schema although a schema later on its `search_path` already holds one. Without it that startup is refused with `POSTGRES_SCHEMA_SHADOWED` (#718). |

`config.yaml` also lists `embedding_model` (default `all-MiniLM-L6-v2`, ~90 MB,
downloaded on first use).

**The Postgres backend is experimental.** Its schema upgrades through the
alembic chain: `ensure_schema(engine)` runs `alembic upgrade head` (constructing
`PostgresBackend` does not; whatever builds the backend calls `ensure_schema`
first, as the test suite and `benchmarks/run_all.py` do), so a Postgres database from an earlier release
gains the tables, columns and indexes this one reads, keeping its users, grants
and stars ([#718](https://github.com/pyrite-wiki/pyrite/issues/718)). There is
no separate upgrade step to run. A database no release ever stamped upgrades
from the start of the chain, and each step skips what it already has.
Startup refuses, before writing anything, when the connection's own schema
(`current_schema()`) holds no Pyrite tables but a schema later on its
`search_path` does (for example an empty `"$user"` schema in front of the
instance in `public`): it would otherwise build a new, empty instance that
hides the existing one. The refusal (`POSTGRES_SCHEMA_SHADOWED`, see
[json-contracts.md](json-contracts.md#postgres-startup-refusals)) names both
schemas. Put the existing instance's schema first on the `search_path`, or drop
the empty schema; set `PYRITE_POSTGRES_ALLOW_NEW_INSTANCE=1` only to create a
new instance there on purpose. A fresh install, with no Pyrite tables anywhere
on the `search_path`, starts as before. Nothing
reads the `search_backend` and `database_url` keys yet: the index is always
SQLite, and only the test suite builds a Postgres backend. If code does
construct it, Pyrite says so once per process, on stderr and in the server log
(never on stdout, and the notice cannot stop the backend being built); set
`PYRITE_POSTGRES_EXPERIMENTAL_ACK=1` to silence it. Limits: an application
that routes logging to stdout has chosen that; the check for "logging already
writes this to stderr" can print the line twice, or, if a child logger's level
is raised above WARNING, not at all.

## Bounded reads (MCP)

Every MCP read that returns a body is bounded, so one call cannot exceed what
its caller can hold (ADR-0034). Tune these when your clients' context windows
are smaller or larger than the defaults assume; the MCP tool descriptions
report whatever values are in force, so an agent reads the numbers that
actually apply.

| Variable | Default | Meaning |
|---|---|---|
| `PYRITE_BODY_CHUNK_DEFAULT` | `8000` | Body characters returned when the caller passed no `body_limit`. 79% of measured bodies arrive whole at this size. |
| `PYRITE_BODY_CHUNK_MAX` | `20000` | Per-body ceiling. A caller's `body_limit` above this is clamped to it, on every read path including `fields`. |
| `PYRITE_BODY_RESPONSE_BUDGET` | `40000` | Total body characters one response may carry across all of its entries (`kb_batch_read`, `kb_search` with `include_body` or `fields`, `kb_list_entries`, `kb_recent`). Bodies fill in request order; entries past the budget return an empty body with `body_truncated` and their true `body_length`. |

All three are read at server start. A value that is not a positive integer, or
a `PYRITE_BODY_CHUNK_DEFAULT` above `PYRITE_BODY_CHUNK_MAX`, stops the server
with a message naming the variable rather than silently falling back — a
deployment that ignores its own tuning is worse than one that will not boot.

Continue a truncated body with `kb_read_body` (offset-based); see
[json-contracts.md](json-contracts.md) for the marker keys.

## AI features

| Variable | Default | Meaning |
|---|---|---|
| `PYRITE_AI_PROVIDER` | unset (`stub`) | `openai`, `anthropic`, `gemini`, `openrouter`, `ollama`, `local`, `stub` or `none`. `stub` and `none` turn AI off. `openai`, `gemini`, `openrouter`, `ollama` and `local` speak the OpenAI API. |
| `PYRITE_AI_MODEL` | provider default | Model name |
| `OPENAI_API_BASE` | unset | Base URL for an OpenAI-compatible provider. Same as `settings.ai_api_base` in `config.yaml`, which wins when set. `gemini` defaults to Google's endpoint and `ollama` to `http://localhost:11434/v1`. |

API keys are the providers' own variables: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`
and `GEMINI_API_KEY`. Pyrite is bring-your-own-key. It uses the first of those
three that is set, whatever the provider, so set only the one you need. `ollama`
needs no key.

When the server records AI usage (`pyrite serve` and the MCP server), a streamed
chat on a provider that speaks the OpenAI API asks for usage with
`stream_options: {"include_usage": true}`. Pyrite does not check that the
provider accepts it. If you point `OPENAI_API_BASE` at a server that refuses
unknown request options, check that it supports `stream_options`.

## Output

| Variable | Default | Meaning |
|---|---|---|
| `PYRITE_FORMAT` | `json` | Default for `--format`: `json`, `yaml` or `rich`. Only commands whose `--format` help names `PYRITE_FORMAT` read it (for example `create`, `link` and the `task` commands); `pyrite search` and `pyrite kb list` ignore it. An explicit `--format` wins. See [json-contracts.md](json-contracts.md). |
| `PYRITE_SEARCH_FIELDS` | lean default | Comma-separated fields for `pyrite search` rows. `*` returns every field. `--fields` wins. |

## Plugins

| Variable | Default | Meaning |
|---|---|---|
| `PYRITE_STRICT_PLUGINS` | `false` | Fail startup if any installed plugin fails to load, instead of skipping it. Recommended in CI. |

## Seeing the effective configuration

```bash
pyrite-admin config show    # merged config with secrets masked (index path included)
pyrite kb list              # registered KBs and their paths
curl localhost:8088/health  # server liveness; embeddings.ready when PYRITE_PREWARM_EMBEDDINGS is on
```
