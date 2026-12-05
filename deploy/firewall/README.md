Status: ruleset authored for the D1 systemd host; NOT yet applied on a live VM in this environment (syntax authored against nftables >= 1.0 conventions; the rehearsal must load and verify it per the checklist below, per runbook convention for runtime-unverified artifacts).

# Firewall: staff-API loopback isolation (decision D-003)

## What this closes

`staff-api-isolation.nft` closes the systemd-host half of decision D-003
(REM-002 plan-review M9; PR #71 review finding 1): the staff/admin API binds
`127.0.0.1:8101`, and on a single-VM systemd deployment every local process
could reach that listener over loopback. A compromised participant API
process (public-facing) or evaluator process could then call staff endpoints
directly, bypassing the admin-origin gateway and its Cloudflare Access
protection (decision D-001).

The ruleset adds one nftables rule to the `inet filter` output chain: DROP
any packet to `127.0.0.1:8101` whose sending socket belongs to the
`bughunt-api` or `bughunt-worker` service users. Together with the
per-service OS identities and `ProtectProc=invisible` in the units, a
compromised public process can neither read the staff API's environment nor
open a connection to it.

Intentionally NOT blocked:

- The reverse proxy serving the admin origin (cloudflared, caddy or nginx as
  root or www-data). It is not matched by the rule, so the admin origin keeps
  working.
- Everything else (postgres connections, the outbound tunnel, operator
  probes): the chain keeps `policy accept`.

Out of scope: the compose-network variant of D-003 (the `api` container can
reach `staff-api` on the shared compose network) is a separate residual risk
tracked in DECISIONS D-003 and the runbook section 6.6; it needs compose
network segmentation, not this file.

## Prerequisites

Run `deploy/systemd/setup-service-users.sh` first. The rule matches users by
name, and nftables resolves the names to UIDs when the ruleset is loaded; a
missing user fails the load.

## Install

```bash
sudo nft -f deploy/firewall/staff-api-isolation.nft
```

The file declares `table inet filter` with a single output-chain rule. If the
host already has an `inet filter` table (ufw and most nftables setups do),
`nft -f` merges into it instead of replacing it; the rule is additive and
the existing policy is untouched. The rule carries a `counter`, so hits are
observable with `sudo nft list ruleset`.

Persistence options (pick one):

- Debian/Ubuntu `nftables.service`: add an `include` for this file from
  `/etc/nftables.conf` (or copy it to `/etc/nftables.d/` and include that
  directory), then `sudo systemctl enable nftables`. The service loads the
  full configuration at boot.
- A dedicated oneshot systemd unit placed after
  `setup-service-users.sh`-created users exist (i.e. after
  `systemd-sysusers` or first boot), running the `nft -f` command above.

Re-runs are safe: `nft -f` on the same file is idempotent for this single
rule.

## Verify

With the stack running (runbook section 6.2):

```bash
# From the participant service user: MUST time out (rule hit).
sudo -u bughunt-api curl --fail --silent --show-error --max-time 3 http://127.0.0.1:8101/readyz

# From the evaluator service user: MUST time out (rule hit).
sudo -u bughunt-worker curl --fail --silent --show-error --max-time 3 http://127.0.0.1:8101/readyz

# From root (what the reverse proxy effectively does): MUST connect (200).
sudo curl --fail --silent --show-error http://127.0.0.1:8101/readyz
```

Then confirm the drops were counted:

```bash
sudo nft list ruleset | grep -A2 'dport 8101'
```

The two blocked probes must show `counter` increments; the root probe must
not. Record the result in the deployment checklist (runbook section 2 step 8).

## Alternative for deployments that cannot apply it

Deployments that cannot load nftables rules (no root on the host, a
container platform without owner matching, or an organizational firewall
restriction) use the documented fallback: explicit residual-risk acceptance
by the owner, recorded in `docs/implementation/REM-002/DECISIONS.md` (D-003).
The acceptance must state that the participant process can reach the staff
API on loopback, and that the compensating controls are the admin-origin
gateway with Cloudflare Access in front of it (decision D-001) plus the
per-service OS identities and `ProtectProc=invisible` from the units. The
risk owner and date go in the decision log entry; the deployment checklist
item stays open until either the ruleset is applied or the acceptance is
recorded.
