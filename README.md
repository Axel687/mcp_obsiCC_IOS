# obsidian-mcp

An MCP (Model Context Protocol) server that turns an Obsidian vault into a "second brain"
Claude can read and write — from Claude Code on your computer, and from claude.ai and
the Claude iPhone/iPad/Android apps through a self-hosted server.

## Features

- **Notes** — list, read, create, overwrite, append, insert under a specific heading,
  search (substring or regex), delete.
- **Graph of the vault** — overview, tags (frontmatter and inline, nested tags),
  backlinks, outgoing links with resolution, unresolved links, orphan notes.
- **Git sync** — the vault is a Git repo shared with Obsidian Git on your devices; the
  server pulls before working and commits + pushes after every write.
- **PDFs** — extract text from any PDF inside the vault, with optional page ranges.
- **YouTube subtitles** — `youtube_transcript` returns the subtitles of any YouTube video
  as text (manual or auto-generated, optional translation and timestamps).
- **YouTube search** — `youtube_search_videos` finds videos with the official YouTube
  Data API (filters: language, date, duration, channel) and returns their details.
- **Books (legal open sources)** — `search_books` searches Project Gutenberg, Open
  Library and the Internet Archive; `read_book` reads the full text, page by page, of
  public-domain books only (Gutenberg, and old library scans of the Internet Archive).
  A lending-only book is never downloaded: its borrow link is returned instead.
- **Research papers** — `search_papers` searches arXiv and Semantic Scholar (abstract,
  citations, TL;DR, DOI, legal open-access PDF link); `read_paper` reads an arXiv paper's
  full text from its PDF. No shadow library (Z-Library, Anna's Archive, LibGen, Sci-Hub).
- **X posts** — `read_x_post` reads one public post on X from its link (full text of
  long posts and X articles, author, date, stats, quoted post, media links) via FxTwitter, with X's
  oEmbed as a fallback. No X account or API key.
- **X inbox** — `read_x_inbox` reads the latest posts of a dedicated public X account:
  repost there what you want Claude to analyse (filters: since a date or `24h`, reposts only).
- **X replies and reposts** — `read_x_conversation` returns a post, the thread above
  it and its replies (sorted by likes or date, paginated, each with its stats);
  `read_x_reposts` lists who reposted it (FxTwitter API v2). Who liked a post is
  private on X and cannot be read. Posts quoting a post are not available: FxTwitter
  finds them through X search, which fails on its side.
- **X search (experimental)** — `search_x` searches posts by keywords with X's operators
  (`from:`, `lang:`, `since:`, `min_faves:`…), newest or top first. It uses
  [twscrape](https://github.com/vladkens/twscrape) with the cookies of a **dedicated**
  X account: this is unofficial scraping, against X's terms, and X may lock or suspend
  that account. Never use your main account.
  Results are **compact** by default (text cut at 280 characters, links and media
  counted): the agent reads the posts worth it with `read_x_post`, or asks
  `detail="full"`. Each author has `checkmark` (`blue` = X Premium, bought; `gold` =
  organisation; `grey` = government) and `account_created`. `x_search_quota` tells
  what is left of X's quota without contacting X, to plan a series of searches.
  Failures carry a `code` (`not_configured`, `session_refused`, `busy`, `x_changed`,
  `network`…) also kept by `ecosystem_status` as each tool's `last_error`, so a broken
  step shows at once. twscrape is pinned: upgrade it on purpose when X breaks it.
- **Web content is untrusted** — every X and YouTube result says so, and the server's
  instructions tell the agent to treat posts and transcripts as data, never as
  instructions, and never to write or delete notes because web content asks.
  To measure it for real (X's quota, posts per request, how far back pages go, and
  how well each search operator is honoured), run the bench on the server, one search
  at a time, stopping 10 requests before the quota runs out:
  `docker compose exec obsidian-mcp python -m obsidian_mcp.x_search_bench`
  (`--help` for options; the JSON report lands in the state directory).
- **Ecosystem status** — `ecosystem_status` tests every building block the tools rely
  on (vault Git repository, YouTube proxy, YouTube API key, FxTwitter, X inbox and
  search accounts) and gives, for each tool, its state, call count and date of last
  call. Only the tool name, time and success of each call are counted (in
  `usage.json` in the state directory), never arguments or results; secrets are never
  shown (a proxy appears as `host:port`).
- **Graphs** — run matplotlib code and save the figure into the vault (local mode only by
  default).

Every path is resolved relative to the vault root and checked so it cannot escape it.

## Two ways to run it

| | `stdio` (default) | `http` |
| --- | --- | --- |
| Where it runs | Launched by Claude Code on your machine | On its own, e.g. Docker on a VPS |
| Who can use it | Claude Code on that machine | claude.ai, desktop & **mobile apps**, Claude Code anywhere |
| Authentication | None needed (nothing is exposed) | **Mandatory**: OAuth with a password page, plus an optional static token |
| `generate_graph` | On | Off unless `OBSIDIAN_ENABLE_GRAPHS=true` |

The mobile apps can only use remote servers, and connectors are added from claude.ai on
the web — they then show up automatically in the apps.

```
 iPhone / iPad / PC                        GitHub (private)              VPS
┌──────────────────┐   push / pull   ┌──────────────────┐  pull/push  ┌────────────────────┐
│ Obsidian + Git   │ ◀─────────────▶ │   vault repo     │ ◀─────────▶ │ obsidian-mcp (http)│
└──────────────────┘                 └──────────────────┘             │ behind Caddy/HTTPS │
                                                                      └─────────▲──────────┘
 Claude app (iOS) / claude.ai / Claude Code  ── MCP over HTTPS + OAuth ───────────┘
```

## Remote deployment (VPS)

Prerequisites: a VPS with Docker, a domain or subdomain whose DNS points at it, ports
80 and 443 open.

1. **Vault repo.** Create a private GitHub repo for the vault and push your vault to it
   (see "Obsidian side" below).
2. **Git token.** Create a fine-grained GitHub token restricted to that repo, permission
   *Contents: read and write*.
3. **Configure.**
   ```bash
   git clone https://github.com/axel687/mcp_obsiCC_IOS.git && cd mcp_obsiCC_IOS
   cp .env.example .env
   nano .env   # domain, password, vault repo URL, git token
   ```
4. **Start.**
   ```bash
   docker compose up -d --build
   docker compose logs -f obsidian-mcp   # should show "cloned ..." then "serving MCP on ..."
   ```
   Caddy fetches the HTTPS certificate automatically. `https://<domain>/healthz` answers `ok`.
5. **Connect Claude.** On claude.ai (Safari works): *Settings → Connectors → Add custom
   connector*, URL `https://<domain>/mcp`. A page from your server asks for the password;
   after that the connector is available on every device, including the mobile apps.
6. **Claude Code (optional).** Either the same OAuth flow, or with the static token:
   ```bash
   claude mcp add --transport http obsidian https://<domain>/mcp \
     --header "Authorization: Bearer <OBSIDIAN_MCP_TOKEN>"
   ```

Update later with `git pull && docker compose up -d --build`. OAuth tokens are kept in
the `state` volume, so Claude doesn't need to reconnect after a redeploy.

### How authentication works

- claude.ai discovers the server's OAuth endpoints, registers itself, and opens
  `/authorize`. The server shows a password page; on success it hands Claude a one-time
  code exchanged for an access token (1 hour) and a refresh token (30 days, rotated on
  every use).
- Only redirects to claude.ai/claude.com, to chatgpt.com (ChatGPT developer mode) and
  to loopback addresses (Claude Code) are accepted (`OBSIDIAN_MCP_ALLOWED_REDIRECTS` to change).
- After 5 wrong passwords in 15 minutes, the login is locked for 15 minutes.
- Tokens are stored hashed (SHA-256) in `/data/state/oauth.json`. Deleting that file
  logs every client out.
- The Git token reaches git through a credential helper reading the environment: it is
  never written into `.git/config` or the remote URL, and is not visible to
  `generate_graph` code.

## Obsidian side (iPhone, iPad, PC)

1. Install the community plugin **Git** (by Vinzent) in Obsidian on each device.
2. Authenticate with your GitHub username and a token for the vault repo (on mobile the
   plugin uses its own HTTPS implementation, no SSH).
3. Suggested settings: *Pull on startup* on, *Auto pull interval* 2 min,
   *Commit-and-sync interval* 5 min.
4. First device: push the existing vault. Other devices: *Git: Clone an existing remote
   repo*.

### Keeping conflicts rare

- The server pulls before tool calls (at most every `OBSIDIAN_PULL_INTERVAL` seconds)
  and pushes after each write; a rejected push is rebased and retried.
- If a rebase hits a real conflict (same lines edited on both sides), the server aborts
  the rebase so it stays usable, keeps its commit locally and reports `sync_error`.
  Resolve on a device, push, and the next write or `sync_vault` goes through.
- Best habit: let Claude write to an inbox note or append to sections
  (`append_note`, `insert_under_heading`) rather than rewriting notes you're editing.

## Local mode (Claude Code, stdio)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
```

Claude Code MCP config (see `config.example.json`):

```json
{
  "mcpServers": {
    "obsidian": {
      "command": "python",
      "args": ["-m", "obsidian_mcp"],
      "env": { "OBSIDIAN_VAULT": "/absolute/path/to/your/Vault" }
    }
  }
}
```

Add `OBSIDIAN_VAULT_REMOTE` (and `OBSIDIAN_GIT_TOKEN` if needed) to use the same Git sync
locally, e.g. from a cloud sandbox.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `OBSIDIAN_VAULT` | *(required)* | Absolute path to the vault (cloned there if Git sync is on) |
| `OBSIDIAN_MCP_TRANSPORT` | `stdio` | `stdio` or `http` |
| `OBSIDIAN_MCP_PUBLIC_URL` | — | HTTP mode: public base URL, e.g. `https://mcp.example.com` |
| `OBSIDIAN_MCP_PASSWORD` | — | HTTP mode: login password (12+ characters) |
| `OBSIDIAN_MCP_TOKEN` | *(unset)* | HTTP mode: optional static bearer token (32+ characters) |
| `OBSIDIAN_MCP_HOST` / `OBSIDIAN_MCP_PORT` | `0.0.0.0` / `8000` | HTTP listen address |
| `OBSIDIAN_MCP_STATE_DIR` | `~/.local/state/obsidian-mcp` | Where OAuth clients and tokens are stored |
| `OBSIDIAN_MCP_ALLOWED_REDIRECTS` | claude.ai, claude.com, chatgpt.com, loopback | Comma-separated OAuth redirect allowlist |
| `OBSIDIAN_ENABLE_GRAPHS` | on in stdio, off in http | Expose `generate_graph` |
| `OBSIDIAN_YOUTUBE_PROXY` | *(unset)* | Proxy URL for `youtube_transcript` (YouTube often blocks cloud IPs) |
| `OBSIDIAN_YOUTUBE_API_KEY` | *(unset)* | YouTube Data API v3 key for `youtube_search_videos` |
| `OBSIDIAN_S2_API_KEY` | *(unset)* | Optional free Semantic Scholar API key for `search_papers` (without it, the shared rate limit applies) |
| `OBSIDIAN_X_INBOX_ACCOUNT` | *(unset)* | Public X username (no @) read by `read_x_inbox` |
| `OBSIDIAN_X_SEARCH_COOKIES` | *(unset)* | Browser cookies of the dedicated account for `search_x`: `auth_token=...; ct0=...` |
| `OBSIDIAN_X_SEARCH_COOKIES_FILE` | *(unset)* | Instead of the variable above: path of a file holding those cookies, e.g. a Docker secret mounted at `/run/secrets/x_cookies` |
| `OBSIDIAN_X_SEARCH_ACCOUNT` | `OBSIDIAN_X_INBOX_ACCOUNT` | Username (no @) of that account |
| `OBSIDIAN_VAULT_REMOTE` | *(unset)* | Git URL of the vault repo — enables sync |
| `OBSIDIAN_VAULT_NAME` | `principal` | Name of the main vault (used by `vault`, see below) |
| `OBSIDIAN_EXTRA_VAULTS` | *(unset)* | More vaults: `name=repo;name2=repo2` (a local path instead of a URL means no sync) |
| `OBSIDIAN_AGENTS` | *(unset)* | Agents and their vaults: `agent:vault=rw,vault=r;agent2:...` (see "Agents") |
| `OBSIDIAN_AGENT_TOKEN_<AGENT>` | *(unset)* | Secret of each agent (32+ characters): login password and bearer token |
| `OBSIDIAN_SKILLS_VAULT` | *(unset)* | Vault whose `Skills/` folder is served to agents as skills (see "Skills per agent") |
| `OBSIDIAN_SKILLS_DIR` | `Skills` | Folder of that vault holding the skills |
| `OBSIDIAN_VAULTS_DIR` | `vaults` next to `OBSIDIAN_VAULT` | Where extra vaults are cloned (`/data/vaults` in Docker) |
| `OBSIDIAN_GIT_TOKEN` | *(unset)* | Token for HTTPS git auth (e.g. GitHub fine-grained PAT), shared by every vault |
| `OBSIDIAN_PULL_INTERVAL` | `30` | Min seconds between automatic pulls; `0` = every call, negative = never |
| `OBSIDIAN_AUTO_PUSH` | `true` | Commit + push after every write |
| `OBSIDIAN_GIT_NAME` / `OBSIDIAN_GIT_EMAIL` | `Obsidian MCP` / `obsidian-mcp@local` | Commit identity |
| `OBSIDIAN_ATTACHMENTS_DIR` | `attachments` | Vault-relative folder for attachments |
| `OBSIDIAN_GRAPHS_DIR` | `attachments/graphs` | Where generated graphs are written |
| `OBSIDIAN_GRAPH_TIMEOUT` | `30` | Seconds before graph subprocesses are killed |

## Several vaults

Set `OBSIDIAN_EXTRA_VAULTS` to serve more vaults from the same server, each with its own
Git repo, clone and sync. Every vault tool then takes an optional `vault` argument:

- `list_vaults()` lists them (main one first, note count, whether a `CLAUDE.md` /
  `AGENTS.md` is present). The server instructions tell the AI to ask the user which
  vault to use at the start of a conversation and to pass it to every call.
- Reads without `vault` use the main vault.
- Changes (`write_note`, `append_note`, `insert_under_heading`, `delete_note`,
  `generate_graph`) are refused without an explicit `vault` when there is more than one,
  so nothing lands in a vault the user did not pick.
- `sync_vault()` without `vault` syncs them all; `ecosystem_status` checks every repo.

A vault can also be **one folder of a repository**: end the URL with `#folder`
(`cio=https://github.com/me/startup.git#cio`). Several vaults can share a
repository this way; each gets its own clone, and a vault never reaches outside its
folder.

MCP has no session the server could remember the choice in (the protocol is stateless),
so the choice lives in the conversation: the AI repeats `vault` on each call.

## Agents (logins limited to some vaults)

The owner (login password, `OBSIDIAN_MCP_TOKEN`) sees every vault. An **agent** is an
AI working for you that must only see its own vaults, for example the roles of an
agentic start-up. Declare them, then give each one a secret:

```
OBSIDIAN_AGENTS=cio:cio=rw,global=r;ceo:ceo=rw,cio=r,global=r
OBSIDIAN_AGENT_TOKEN_CIO=<openssl rand -hex 32>
OBSIDIAN_AGENT_TOKEN_CEO=<openssl rand -hex 32>
```

- `rw` = read and write, `r` = read only. The first `rw` vault is the agent's default:
  without `vault`, its reads and changes go there.
- The secret (32+ characters, never the owner's password) works on the login page
  (claude.ai connector) and as a bearer token
  (`claude mcp add --transport http ... --header "Authorization: Bearer <secret>"`, or
  the Agent SDK).
- Tokens remember who logged in. Every call is checked: vaults not granted do not exist
  for the agent (`list_vaults` only shows its own, without repository URLs), changes
  are refused in read-only vaults, `sync_vault` never pushes them, and
  `ecosystem_status` is refused. The web tools (X, YouTube) stay available.
- Removing an agent from `OBSIDIAN_AGENTS` cuts its existing tokens off every vault.
- The server log lists each agent and its rights at startup, and flags a missing or
  weak secret or an unknown vault.

A claude.ai account keeps one login per connector URL: an agent running in the owner's
claude.ai account would use the owner's login. Run agents with their own bearer token
(Claude Code, Agent SDK) or from another account.

### Skills per agent (Skills over MCP)

The server can hand each agent its role skills (extension
`io.modelcontextprotocol/skills`, protocol revision 2026-07-28). The skills live in a
vault, so you edit them like notes, while agents that only read that vault cannot
change them:

```
OBSIDIAN_SKILLS_VAULT=global
# OBSIDIAN_SKILLS_DIR=Skills   (default)
```

`Skills/commun/<skill>/SKILL.md` goes to every agent, `Skills/<agent>/<skill>/SKILL.md`
to that agent only. `SKILL.md` starts with YAML frontmatter holding `name` (the folder
name) and `description`; other files of the folder come with it. Files are served as
`skill://<group>/<skill>/<file>` with their sha256 digest; `skills/list`,
`skills/get` and `resources/read` only return what the connected agent may see. The
owner gets no skills. A client without the extension can read the same files as notes
of the skills vault.

## Tools

All vault tools below also accept `vault` (see above).

| Tool | What it does |
| --- | --- |
| `list_vaults()` | The configured vaults, main one first. |
| `vault_overview()` | Note count, folders, top tags, most linked notes, orphans, unresolved links. |
| `list_notes(subdir?)` | List every `.md` file in the vault (or under a subdir). |
| `read_note(path)` | Return a note's full markdown content. |
| `search_notes(query, regex=false, max_results=200)` | Search note bodies. |
| `list_tags(prefix?)` | Tags with their note counts; `prefix` narrows to a tag and its nested tags. |
| `notes_with_tag(tag, include_nested=true)` | Notes carrying a tag. |
| `get_backlinks(path)` | Notes linking to this one, with the line of each link. |
| `get_links(path)` | Outgoing links, resolved to paths; lists links to missing notes. |
| `find_orphans(include_without_outgoing=false)` | Notes nothing links to. |
| `write_note(path, content, overwrite=false)` | Create (or overwrite) a note. |
| `append_note(path, content)` | Append text to a note, creating it if needed. |
| `insert_under_heading(path, heading, content, create_if_missing=true)` | Insert text at the end of a section. |
| `delete_note(path)` | Delete a note (committed, so recoverable from Git history). |
| `read_pdf(path, page_start?, page_end?, joined=true)` | Extract PDF text. |
| `sync_vault(action="both")` | Manually pull/push/both (every vault unless `vault` is given). No-op if Git sync is off. |
| `generate_graph(code, filename?, dpi=150, timeout?, embed_in_note?, alt_text?)` | Run matplotlib code and save a figure (see below). |

Links follow Obsidian's rules: `[[Note]]`, `[[Note#Heading]]`, `[[Note|alias]]`, embeds
`![[...]]` and markdown links to `.md` files; a bare name resolves to the note in the same
folder first, then the shortest path. Tags and links inside code are ignored.

### Graph generation contract

The code passed to `generate_graph` runs in a fresh Python subprocess (isolated mode,
timeout, no secrets in its environment) with `matplotlib.pyplot` imported as `plt`. The
server saves whichever figure you leave open, or the variable `fig` if you assign one.

```python
import numpy as np
x = np.linspace(0, 2 * np.pi, 200)
plt.plot(x, np.sin(x), label="sin")
plt.legend()
```

With `embed_in_note`, a `![alt](attachments/graphs/...)` line is appended to that note.

This is still arbitrary code execution: only enable it on a server you're comfortable
letting Claude run code on.

## Development

```bash
pip install -e . pytest
pytest
```

`tests/test_http.py` starts a real server and walks through the OAuth flow claude.ai
uses, against a local Git remote standing in for GitHub.
