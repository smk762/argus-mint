---
status: proposed
date: 2026-12-06
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [ipfs, compose, security]
---

# 0015. Publish the Kubo RPC on 127.0.0.1 only, with no override of its address

## Context and problem

The Kubo node that pins card images and metadata has an RPC API on port 5001. The API has no authentication, and it
can pin, unpin and read the node's keys (compose.yaml header; docs/deploy.md "Keep the RPC on 127.0.0.1"). When the
local node arrived, compose published the RPC as `${IPFS_API_PUBLISH:-127.0.0.1:5001}:5001`: loopback by default,
but any value in `.env` or the shell could change the address (commit 7c6614d).

CLAUDE.md listed "The Kubo RPC (5001, admin-level) is exposed" as a gap. It was only partly checked, because
`IPFS_API_PUBLISH` could still override the address (#41). An audit flagged the same thing: a value like
`0.0.0.0:5001` publishes the admin API to every interface without any warning (audit pack
`pack-argus-mint-8bdd8230a6`).

## Decision drivers

- The RPC is admin-level and unauthenticated (compose.yaml; docs/deploy.md).
- Nothing reached through compose needs the RPC off the host. A remote node is reached through an SSH tunnel or a
  private network on the VPS's own node, which doesn't use compose (docs/deploy.md "Why not `compose.yaml` there").
- Port clashes with another local node are real (docs/deploy.md picks 5002 for the tunnel).

## Considered options

1. **Fix the address at 127.0.0.1 and let the environment move only the port** (`IPFS_API_PORT`). Chosen.
2. **Keep `IPFS_API_PUBLISH`, but fail the compose run unless it binds loopback.** Rejected: compose can't validate a
   variable's value, so it would need a wrapper script that `docker compose up` doesn't run.
3. **Hard-code `127.0.0.1:5001`.** Rejected: it gives no way past a port clash on the host.

## Decision

`compose.yaml` publishes kubo's RPC as `"127.0.0.1:${IPFS_API_PORT:-5001}:5001"`. No variable sets its address.
`must_never::test_kubo_rpc_is_published_on_localhost_only` refuses any mapping of container port 5001 that isn't on
127.0.0.1. That covers an address from the environment, all interfaces, and the long syntax without `host_ip`. The
rule's row moves from CLAUDE.md's gaps to INVARIANTS.md.

## Consequences

- Good: no `.env` or shell value can expose the admin API, and the rule is fully checked.
- Bad: an existing `IPFS_API_PUBLISH` is now ignored without a warning, so a setup that used it only for the port
  must set `IPFS_API_PORT` instead (CHANGELOG "Unreleased").
- Bad: reaching a compose node's RPC from another machine now needs a tunnel. That was already the documented way.

## When to revisit

If a consumer needs the RPC on a private-network address from compose itself, rather than through a tunnel.

## Sources

- Commit 7c6614d (the local Kubo node and `IPFS_API_PUBLISH`); smk762/argus-mint#41 (the "Must never happen" gap).
- `compose.yaml` header; docs/deploy.md "Keep the RPC on 127.0.0.1" and "Why not `compose.yaml` there".
- Audit pack `pack-argus-mint-8bdd8230a6`; this change's PR.
