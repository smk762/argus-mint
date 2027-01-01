# Deploying argus-mint to Base

How to set up a deployer wallet, fund it, and deploy `Card`, `Deed` and `Ledger`. Start on **Base Sepolia** (testnet, chain 84532); mainnet (`base`, chain 8453) works the same way with real ETH.

Nothing here needs a paid API key. Deploying talks to a public JSON-RPC endpoint, and the contract source is verified on Sourcify, which is free.

## 1. Create the deployer wallet

The deployer is an ordinary Ethereum account: a private key and its address. It pays gas for the deployment, and unless you set the roles in step 3 it also gets every role on the new contracts.

Create it straight into Foundry's encrypted keystore, so the private key is never written to disk unencrypted:

```bash
cast wallet new deployer        # prompts for a password; prints the address
cast wallet list                # shows: deployer (Local)
cast wallet address --account deployer
```

The key is stored, encrypted with that password, in `~/.foundry/keystores/deployer`.

**Back it up.** If this machine dies, the keystore file goes with it:
- Copy the encrypted keystore file `~/.foundry/keystores/deployer` to safe offline storage.
- Store its keystore password in a password manager. The file is useless without the password.

Do not decrypt or print the raw private key to a terminal (it ends up in scrollback and terminal logs). Don't store the key in a plaintext file, a `.env`, shell history or a chat. `.env` holds only the *account name* (`DEPLOYER_ACCOUNT=deployer`), never a key.

**Already have a key?** `cast wallet import deployer --interactive` asks for it (input is hidden) and stores it the same way.

### Why not `cast wallet new` and save the key?

Plain `cast wallet new` prints the private key to the terminal. That works: fund the address, then `cast wallet import` the key. But the key then sits in your scrollback, and possibly a terminal log, and wherever you pasted it. `cast wallet new deployer` gives you the same account without the key ever appearing on screen.

## 2. Fund it

Send Base Sepolia ETH to the address from step 1. About **0.01 ETH** covers deploying all three contracts with plenty to spare; Base gas is cheap.

**Recommended: Google's faucet, then bridge.** [Google Cloud's Web3 faucet](https://cloud.google.com/application/web3/faucet/ethereum/sepolia) needs only a Google sign-in. It pays out *Ethereum* Sepolia ETH, not Base Sepolia, so bridge it across afterwards:

1. Request Sepolia ETH from the faucet, sent to the deployer's address.
2. Send it to Base Sepolia's bridge on Ethereum Sepolia: `0xfd0Bf71F60660E2f608ed56e1659C450eB113120` (the `L1StandardBridge`). ETH sent to this contract from an ordinary wallet arrives at **the same address** on Base Sepolia, usually within a few minutes:
   ```bash
   cast send 0xfd0Bf71F60660E2f608ed56e1659C450eB113120 --value 0.04ether \
     --account deployer --rpc-url https://ethereum-sepolia-rpc.publicnode.com
   ```
   Send less than the faucet gave you: keep about 0.005 ETH back for this transaction's Ethereum Sepolia gas. 0.01 ETH on Base Sepolia is enough to deploy.

Only send to this address from a wallet account, not from a contract or a multisig: anything else can't receive the deposit at the same address. Checked 2026-11-08: the contract reports Base Sepolia (chain 84532) as its destination and is not paused.

**Alternatives** (most need an account): the Coinbase Developer Platform faucet, and Alchemy's or QuickNode's faucets, pay out Base Sepolia ETH directly.

Check the balance on both chains:

```bash
ADDR=$(cast wallet address --account deployer)
cast balance --ether --rpc-url https://ethereum-sepolia-rpc.publicnode.com $ADDR   # Ethereum Sepolia (faucet)
cast balance --ether --rpc-url https://sepolia.base.org $ADDR                      # Base Sepolia (after the bridge)
```

For mainnet, send real ETH on Base to the same address. Bridged from Ethereum, or withdrawn from an exchange to the **Base** network, not Ethereum mainnet.

## 3. Configure

```bash
cat deploy.env.example >> .env
```

The defaults deploy to Base Sepolia with the deployer holding every role. Uncomment lines in `.env` to change that:

| Setting | What it controls | Default |
|---|---|---|
| `ADMIN` | grants and revokes the other roles; sets the base URI and royalties; withdraws mint proceeds | deployer |
| `SIGNER` | signs mint vouchers (the consumer's server key) | `ADMIN` |
| `MINTER` | mints Deeds | `ADMIN` |
| `METADATA_OPERATOR` | refreshes or freezes a Card's metadata | `ADMIN` |
| `COMMITTER` | posts Ledger commitments and roots | `ADMIN` |
| `CARD_NAME` / `CARD_SYMBOL` | token name and symbol | `argus-mint Card` / `CARD` |
| `CARD_BASE_URI` | prefix of a Card's `tokenURI` until its metadata is frozen; ends with `/`; `ADMIN` can change it later | empty |
| `DEED_NAME` / `DEED_SYMBOL` | soulbound deed name and symbol | `argus-mint Deed` / `DEED` |
| `ROYALTY_RECEIVER` / `ROYALTY_BPS` | ERC-2981 resale royalty | `ADMIN` / 0 |

Leave unused lines commented out: an empty value is not the same as unset.

**Testnet:** the defaults are fine.

**Mainnet:** split the roles.
- `ADMIN` should be a multisig (e.g. a Safe on Base), so one lost or leaked key can't take the contracts.
- `SIGNER` is a separate key held by the consumer's server. It is the key `argus-mint publish` signs vouchers with (`--account` or `$ARGUS_MINT_SIGNER_KEY`).
- The deployer then only pays gas and holds nothing afterwards.

## 4. Deploy

```bash
make deploy                       # Base Sepolia
make deploy NETWORK=base          # Base mainnet
```

Forge asks for the keystore password, deploys the three contracts, grants the roles, and verifies the source on Sourcify. It prints the addresses:

```
Card   0x…
Deed   0x…
Ledger 0x…
```

They are also saved under `contracts/broadcast/Deploy.s.sol/<chain id>/run-latest.json`.

### Verification

Sourcify is the default. Blockscout (`base-sepolia.blockscout.com`, `base.blockscout.com`) shows Sourcify-verified sources automatically. To verify somewhere else:

| Command | Verifies on | Key needed |
|---|---|---|
| `make deploy VERIFIER=blockscout` | Blockscout | none |
| `make deploy VERIFIER=etherscan` | Basescan | `ETHERSCAN_API_KEY` in `.env` (try a free key first) |
| `make deploy VERIFIER=none` | skip verification | — |

Basescan also takes an upload without a key, at `https://sepolia.basescan.org/verifyContract?a=<address>` (or `basescan.org`): choose *Solidity (Standard-Json-Input)*, upload the contract's compiler input, and paste its ABI-encoded constructor arguments without the `0x`. Write the input from `contracts/`, at the commit that was deployed:

```bash
forge verify-contract <address> src/Card.sol:Card --chain 84532 --verifier sourcify --show-standard-json-input > Card.json
```

### RPC

`BASE_SEPOLIA_RPC_URL` / `BASE_RPC_URL` in `.env` default to the public endpoints. If one is rate-limiting or down, swap in another from `deploy.env.example`, or a provider URL.

## 5. After deploying

1. Note the three addresses: the README's demo section and the consumer's config need them.
2. Check the roles landed where you meant, for example:
   ```bash
   cast call <CARD> "hasRole(bytes32,address)(bool)" $(cast keccak SIGNER_ROLE) <SIGNER> --rpc-url https://sepolia.base.org
   ```
3. Mint a test card, end to end. `publish` and each step that sends a transaction ask for the keystore password (step 6 below avoids the prompts).
   ```bash
   make ipfs                                   # local Kubo node for the image and metadata
   export ARGUS_MINT_ACCOUNT=deployer          # sign and send as the keystore account

   # render through darkroom into a local draft: nothing is pinned or signed yet
   argus-mint draft --template templates/example-portrait-v1.yaml --out drafts/demo-1 \
     --var gender=female --var role=ranger --var colour=emerald --var "pose=on guard" --var background=forest \
     --seed 42 --asset demo-1 --to <PLAYER> --name "Demo Ranger" --darkroom http://127.0.0.1:8106

   # look at drafts/demo-1/art.png, then both reviewers decide (--reject --note "…" closes that image)
   argus-mint review drafts/demo-1 --as moderator --by <you> --approve
   argus-mint review drafts/demo-1 --as owner --by <PLAYER> --approve

   # pin, build metadata, sign the voucher (SIGNER_ROLE)
   argus-mint publish drafts/demo-1 --network base-sepolia --card <CARD> \
     --ipfs-api http://127.0.0.1:5001 > demo-1.json

   argus-mint submit demo-1.json --card <CARD>   # sends the voucher; prints the token id
   argus-mint freeze --card <CARD> --token-id 1 --uri <metadata_cid from demo-1.json>   # METADATA_ROLE
   ```
   `submit` refuses a voucher for any contract but `--card` (or `$ARGUS_MINT_CARD`), then checks what the contract would refuse: a signer without the role, an asset already minted, an expired voucher, or the wrong chain. Those cost no gas. Any account may submit; in production that's the player's wallet.
4. Anchor a Merkle root. The leaves are 32-byte record hashes, one per line:
   ```bash
   argus-mint anchor leaves.txt --ledger <LEDGER> --epoch 1 --tree epoch-1.json   # COMMITTER_ROLE
   ```
   Keep the `--tree` file: proofs for individual records come from it.
5. On mainnet, once the multisig admin works, the deployer can be emptied. It holds no roles if `ADMIN` was set.
6. Unattended signing (servers, cron): put the keystore password in a file only that user can read, and point at it:
   ```bash
   export ARGUS_MINT_KEYSTORE_PASSWORD_FILE=/run/secrets/argus-mint-signer   # mode 600
   ```
   Or give the raw key in `$ARGUS_MINT_SIGNER_KEY`, if your secret store hands out environment variables. A key is never accepted as a command-line argument: it would end up in shell history and in `ps`.

Contracts are not upgradeable: a new version is a new deployment, with new addresses.

## 6. Pin on a VPS (optional)

A Kubo node at home sits behind NAT. Gateways reach it only through relays, slowly, and not at all while the machine is off. A small VPS with a public IP fixes both without opening any home port. Minting reaches the VPS node's RPC through an SSH tunnel.

**On the VPS, run Kubo natively**, not in Docker. [scripts/kubo-vps.sh](../scripts/kubo-vps.sh) installs and verifies it, creates a node with the `server` profile, binds the RPC and gateway to 127.0.0.1, and starts it as the `ipfs` systemd service:

```bash
scp scripts/kubo-vps.sh <user>@<vps>:
ssh <user>@<vps>
GATEWAY_PORT=8180 bash kubo-vps.sh                      # pick a free port if 8080 is taken
sudo ufw allow 4001/tcp && sudo ufw allow 4001/udp     # swarm: the only public port
```

Why not `compose.yaml` there: Docker's port publishing puts address translation between the node and the internet. The node then advertises the wrong ports, and with rootless Docker it can't accept incoming connections at all. Gateways can fetch only over connections the node opened itself, so images load slowly or never. That's what happened to the first mainnet demo cards. `compose.yaml` is fine for a local node, where no one needs to dial in.

Keep the RPC on 127.0.0.1: it can pin, unpin and read the node's keys.

**From the minting machine**, open a tunnel and pin through it:

```bash
ssh -N -L 5002:127.0.0.1:5001 <user>@<vps>            # keep running (autossh or a systemd unit for servers)
argus-mint publish <draft dir> ... --ipfs-api http://127.0.0.1:5002
```

Port 5002 keeps it apart from a local node on 5001. With Tailscale or WireGuard, bind the RPC to the VPS's tunnel address instead and skip the SSH step.

**Check it from outside.** Both dials should succeed. Then any gateway should serve a pinned image within seconds:

```bash
ipfs swarm connect /ip4/<vps ip>/tcp/4001/p2p/<peer id>
ipfs swarm connect /ip4/<vps ip>/udp/4001/quic-v1/p2p/<peer id>
```

**Moving content pinned elsewhere.** Export each CID as a CAR file, copy it over, and import it. Imported roots are pinned:

```bash
curl -sfX POST "http://127.0.0.1:5001/api/v0/dag/export?arg=<cid>" > <cid>.car   # where it is pinned now
scp <cid>.car <user>@<vps>:
ssh <user>@<vps> ipfs dag import <cid>.car
```

Each card needs about 1.7 MB (image plus metadata), so 1,000 cards take about 2 GB. Kubo uses 1–2 GB of RAM.

For mainnet, consider a pinning service as a second copy, so cards survive the VPS going down.

## 7. GPU leases through argus-iris (optional)

argus-mint runs nothing on a GPU itself. Card art is rendered by argus-darkroom, which takes its own GPU leases; mint only tells it the priority (`X-Argus-Priority: batch` for sample and library runs, nothing for a draft someone is waiting on). The one GPU job mint asks for directly is a **bio**: a model in Ollama, which mint calls directly (`ARGUS_MINT_WRITER_URL`, e.g. `http://<gpu-host>:11434`; its OpenAI-compatible `/v1/chat/completions`). With the broker configured, `argus-mint serve` (and the CLI) takes a lease on `ollama:<model>` for each bio reply: `interactive` for a draft, `batch` for samples. When the broker places the lease on a node, the bio is written on **that node's Ollama** (the lease's `base_url`), where the VRAM was reserved; under the fallback, on `ARGUS_MINT_WRITER_URL`. `ARGUS_MINT_WRITER_KEY`, if set, goes only to `ARGUS_MINT_WRITER_URL`, never to a node the broker names, and over plain `http://` only to loopback or a host listed in `ARGUS_PLAIN_HTTP_KEY_HOSTS` (argus-cortex withholds it otherwise, with a warning).

Set these in `.env` (compose passes them to the `mint` service), or once for every Argus service on the host in the suite file (`~/.config/argus/suite.env`, mode 600; for the container, `/etc/argus/suite.env` on the host, owned by root, group `argus` (gid 8120), mode 640, whose directory compose.yaml mounts read-only with `group_add: ["8120"]`; `python -m argus_cortex.settings --container` prints the host steps, and a host without the directory still starts): what `.env` sets wins. The URL and the token are all it needs: argus-cortex reads the tenant from the committed [gpu-tenant.yaml](../gpu-tenant.yaml) in the working directory or at `/app/gpu-tenant.yaml`, where the image ships it. With a bio writer configured, `argus-mint serve` registers the tenant with the broker at startup, keeps it registered and signs off at shutdown; startup never waits on the broker. The CLI registers with its first lease.

| Variable | Value |
|---|---|
| `ARGUS_GPU_BROKER_URL` | the broker, e.g. `http://<broker-host>:8120` (unset: no lease; or keep it and set `ARGUS_GPU_COORDINATOR=none`) |
| `ARGUS_GPU_BROKER_TOKEN` | the suite's shared caller token. Host `.env` or the suite file only, never a repo |
| `ARGUS_GPU_BROKER_FALLBACK` | `none` or `lease`: what to use when the broker can't be reached. Cortex defaults to `lease` (a local lock); mint's host usually has no GPU of its own, so `none` is the usual choice |

The client fails open: if the broker can't be reached (or has no lease routes yet, a `404`), the fallback is used and the bio is written anyway. A refused or timed-out lease fails the bio like any writer error, and the draft request reports it.

## 8. Posting through argus-herald (optional)

argus-herald posts approved teasers from a laptop: it polls `GET /posts/ready` and reports each post back with `POST /drafts/{id}/posted` ([projects.md](projects.md#posting)). Both routes need herald's poster token. Give it its own token, not the moderator's:

| Variable | Value |
|---|---|
| `ARGUS_MINT_POSTER_TOKEN` | a long random string, set in mint's `.env` and in herald's config. It reads `GET /posts/ready` and records posts, and does nothing else; the server refuses to start when it equals `ARGUS_MINT_MODERATOR_TOKEN` |
| `ARGUS_MINT_ANCHORS_DIR` | where `argus-mint teasers anchor` keeps each project's anchors and trees (default `anchors`; `/data/anchors` in the image), outside any repository. Back it up with the drafts: a root on-chain is only useful with its tree |

Herald reaches mint server to server (no `Origin`), so CORS doesn't apply. If mint is only on localhost, reach it over an SSH tunnel or the tailnet, as for the Kubo RPC above.

## 9. Behind a public hostname (optional)

The suite's services bind loopback by default; a public hostname for one is a reverse proxy or tunnel (Caddy, a Cloudflare Tunnel) on its host, terminating TLS and forwarding to the loopback port. For mint, settle who may read it first:

- **Who may read it.** Most reads need no token, as on localhost, and they include drafts that aren't approved yet, with their images ([api.md](api.md#drafts)). Mint has no setting that closes them. If unreleased cards must stay private, put access control in front of the hostname before you point it at mint: a VPN or Cloudflare Access, not basic auth, which takes the `Authorization` header that mint's own tokens use.
- **Serving mint.** Leave `MINT_PUBLISH` at `127.0.0.1:8108` and point the proxy or tunnel at it. Set `ARGUS_MINT_CORS_ORIGINS` to the UIs' origins (`https://studio.example.org`, each named), `ARGUS_MINT_TRUSTED_HOSTS` to mint's own public name (`mint.example.org`; without it every request through the proxy is a `403`), and `ARGUS_MINT_SIWE_DOMAIN` to the host wallets show the owner. Writes still need the moderator token, the poster token or an owner's signature. Never publish `:8108` on every interface instead, and never Kubo's RPC (5001) at all.
- **Reaching the siblings.** A mint container reaches the host as `host.docker.internal`, which is not the host's loopback: a sibling published on `127.0.0.1` there refuses it. Give mint each sibling's public `https://` URL (`ARGUS_<PEER>_URL` in the suite file, read by every service on the host, or mint's own `ARGUS_MINT_<PEER>_URL`), or put both on a shared Docker network and use the service name. Darkroom is the exception: compose.yaml always gives the container a darkroom URL (the host's, by default), so the suite file's is never reached. Set `ARGUS_DARKROOM_URL` or `ARGUS_MINT_DARKROOM_URL` in `.env`.
- **Tokens go over https.** Each sibling is sent only its own service token (cortex ADR-0012): the suite-wide `ARGUS_<PEER>_API_TOKEN` (`ARGUS_LENS_API_TOKEN`, `ARGUS_CURATOR_API_TOKEN`, `ARGUS_FORGE_API_TOKEN`, `ARGUS_PROOF_API_TOKEN`), one line in the suite file for the service and its callers, with lens also taking `ARGUS_MINT_LENS_TOKEN` or `LENS_API_TOKEN` first and proof `ARGUS_MINT_PROOF_API_TOKEN`. `ARGUS_MINT_WRITER_KEY` goes only to the writer. None is sent over plain `http://` to a host that is neither loopback nor listed in `ARGUS_PLAIN_HTTP_KEY_HOSTS` (`host:port`, comma-separated): the service then answers 401. Use the `https://` hostname, or list a host only on a private network you trust.
