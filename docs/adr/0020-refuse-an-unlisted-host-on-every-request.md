---
status: proposed
date: 2027-01-01
deciders: [smk762]
supersedes: []
superseded-by: []
tags: [security, server, dns-rebinding]
---

# 0020. Refuse an unlisted Host on every request, and trust mint's own service names

## Context and problem

Mint's write guards check the unsafe methods only, and most of its reads need no token (ADR-0018). A page loaded from
a DNS name rebound to mint's address is same-origin with it, so it could read drafts that aren't released yet, with
their images.

argus-cortex has `HostGuard` for this (its ADR-0016). On its own it accepts an IP address, `localhost` and listed
names. argus-assay's proxy reaches mint at `mint:8108`, and mint had no setting that lists a name.

## Decision drivers

- Reads need the same protection as writes (argus-cortex ADR-0016).
- The suite's compose deployments must keep working when they raise mint's image.

## Considered options

1. **`HostGuard`, trusting `ARGUS_MINT_TRUSTED_HOSTS` plus `mint` and `argus-mint`.** Chosen; argus-puppet does the
   same (its ADR-0014).
2. **`HostGuard` with the listed names only.** Rejected: argus-assay's proxy would get `403` until mint was
   configured.

## Decision

`create_app` adds `HostGuard` with the configured `ARGUS_MINT_TRUSTED_HOSTS` and `OWN_HOSTS`. Both are trusted for
the `Host` check only, not by `cross_site_refuse`. Cross-site write trust is kept separate in `ARGUS_MINT_WRITE_HOSTS`,
which `cross_site_refuse` reads: a page mint serves itself under a name in `ARGUS_MINT_TRUSTED_HOSTS` still cannot
write unless that name is also in `ARGUS_MINT_WRITE_HOSTS`.

## Consequences

- Good: a rebound public name reads nothing. A single-label name has no public DNS record to rebind.
- Bad: a caller that uses another name (a machine name, a proxy's name, `host.docker.internal`, a generated container
  name) gets `403` until it is listed. The release note says so.
- Bad: a local resolver can answer for `mint` or `argus-mint`, and both are trusted outside a container network too.

## When to revisit

When cortex's `HostGuard` learns a service's own peer name by itself.

## Sources

- argus-cortex#447; argus-cortex ADR-0016; argus-puppet ADR-0014.
- argus-assay `web/next.config.ts` (`ASSAY_MINT_PROXY`); argus-herald (`ARGUS_MINT_URL`).
