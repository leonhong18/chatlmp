# Security Policy

## The security model

Chat LMP is local-first by design: the API and the UI bind to `127.0.0.1` only, and the app makes no outbound
network requests beyond that (PyPSA's release check is turned off; the API's CDN-loaded `/docs` explorer is off unless
`CHATLMP_API_DOCS=1`; only `chatlmp cases fetch` (the public test cases, from Google Drive and GitHub), the data
scripts, and any fetchers a plug-in you install adds, which you start yourself, reach the internet: docs/security.md).
The CLI and the MCP server run in-process and talk to the local data directory; only `snapshot pull` sends requests to
the locally running API (to fetch a UI session as a snapshot), and `doctor` and `ui` check that the API answers.

Because a browser tab from any site can still send requests to `127.0.0.1` while you have Chat LMP open, the API
checks the `Origin` and `Host` headers on requests that change state (including the WebSocket handshake), so a page
you have open elsewhere cannot drive your session. This is a defense for a tool that is meant to run on a single
machine for a single user, not a multi-tenant or internet-facing security boundary — see "Scope" below.

## Uploads over MCP

An uploaded or imported model (`Open case…`, or `cases import` from the CLI) is sealed from the **MCP tools**: an
MCP client cannot read an uploaded case's contents unless the server was started with `--allow-uploads`, because the
agent on the other end of that connection may be running off this machine. The default (refused over MCP) is the
safe one; only turn `--allow-uploads` on when you trust that agent with the model's contents.

The seal covers the MCP tools only. An agent that can run shell commands or read files on this machine — Claude
Code, Codex, or this repository's own bundled plugin and skill, all of which reach Chat LMP through the
`chatlmp` CLI rather than only through MCP — can read an uploaded model through the CLI or directly under
`$CHATLMP_DATA/uploads/`. Chat LMP itself never sends an uploaded model anywhere over the network; the CLI
not being sealed is a reflection of that agent's own filesystem and shell access, not a bug in Chat LMP. Keep a
model you need sealed away from such an agent, or run that agent in a sandbox without the data directory.

## Scope

- **In scope:** the API's local-only binding and its Origin/Host checks, the MCP tools' upload boundary, path
  handling in the importers and the uploads directory, and anything that would let a request or a crafted input
  file reach outside the local data directory or execute unexpected code.
- **Out of scope:** the CLI not sealing uploaded models (by design — see above), running Chat LMP on a shared or
  internet-facing host (it is not designed for that; see the README's "Data and licences" and the local-only
  statement above), the accuracy of a power-flow result, and issues in third-party dependencies that should be
  reported to those projects directly.
- Chat LMP never fetches, ships, or is tested with a restricted (CEII) network model; nothing in the importer
  refuses one if you open it yourself, but an opened model stays on your machine and MCP agents cannot see it (see
  above). Reports that involve such data will be handled, but please do not attach the data itself to a report.

## Reporting a vulnerability

Please report security issues through GitHub's private vulnerability reporting for this repository (the
repository's **Security** tab → **Report a vulnerability**), rather than opening a public issue. This lets a fix
land before the issue is public. There is no security contact email for this project; private vulnerability
reporting on GitHub is the only channel.

We'll acknowledge a report and work with you on a fix and a disclosure timeline before anything is made public.
