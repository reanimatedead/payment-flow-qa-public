# Security policy

This repository is a personal portfolio: an HR evaluation app and payment-flow tests built on
fictitious companies, people and amounts. It is not a production service and holds no real data.

## Reporting a problem

Please report a vulnerability privately through GitHub's
**Security → Report a vulnerability** form on this repository (private vulnerability reporting),
not in a public issue. Include the file and line, the steps to reproduce, and what an attacker gains.

## What is checked automatically

See "自動で回っている点検（ボット一覧）" in the README: tests including authorization and IDOR,
mutation checks on the authorization rules, ZAP baseline and API scans that fail on unexplained
alerts, a secret scan of the full git history, and pinned GitHub Actions updated by Dependabot.
