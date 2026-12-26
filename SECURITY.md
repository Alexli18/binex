# Security Policy

## Reporting a vulnerability

Please report vulnerabilities privately, not in a public issue:
[open a private report](https://github.com/Alexli18/binex/security/advisories/new).

Helpful details: the affected version, the steps to reproduce, and what an
attacker gains.

## Supported versions

Fixes go into the latest release. Please upgrade before you report a problem.

## What to know before you expose Binex

Binex is made to run on your own computer. The Web UI has no login, and whoever
opens it can run workflows with your API keys. Read
[Network exposure](docs/features/security.md#network-exposure) before you make
any part of it reachable from other hosts.
