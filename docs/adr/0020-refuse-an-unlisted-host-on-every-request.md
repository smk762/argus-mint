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

1. **`HostGuard`, trusting `ARGUS_MINT_TRUSTED_HOSTS` plus `mint` and `argus-mint`.** Rejected: a local resolver,
   hosts file, or search-domain suffix can answer for single-label names, so built-in service names are a convenience
   only and are not a DNS-rebinding defence.
2. **`HostGuard` with the listed names only.** Chosen: callers using `mint` or `argus-mint` must list them explicitly
   in `ARGUS_MINT_TRUSTED_HOSTS`.

## Decision

`create_app` adds `HostGuard` with the configured `ARGUS_MINT_TRUSTED_HOSTS` only (alongside `HostGuard`'s own IP and
`localhost` allowance). Built-in service names (`mint`, `argus-mint`) are not trusted on the `Host` check or by
`cross_site_refuse`. Cross-site write trust is kept separate in `ARGUS_MINT_WRITE_HOSTS`, which `cross_site_refuse`
reads: a page mint serves itself under a name in `ARGUS_MINT_TRUSTED_HOSTS` still cannot write unless that name is also
in `ARGUS_MINT_WRITE_HOSTS`.

## Consequences

- Good: a rebound public name or a locally resolved `mint` / `argus-mint` name reads nothing.
- Bad: a caller that uses a service name (`mint`, `argus-mint`), a machine name, a proxy's name, `host.docker.internal`,
  or a generated container name gets `403` until it is listed in `ARGUS_MINT_TRUSTED_HOSTS`. The release note says so.

## When to revisit

When cortex's `HostGuard` learns a service's own peer name by itself.

## Sources

- argus-cortex#447; argus-cortex ADR-0016; argus-puppet ADR-0014.
- argus-assay `web/next.config.ts` (`ASSAY_MINT_PROXY`); argus-herald (`ARGUS_MINT_URL`).
