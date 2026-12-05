#!/usr/bin/env bash
# setup-service-users.sh: bootstrap the per-service OS identities for the Bug
# Hunt CTF systemd deployment (PR #71 review finding 1, P1).
#
# Why: the three units used to share ONE user (bughunt), so a compromised
# participant API process could read the staff API's /proc/<pid>/environ and
# steal its credentials, and one leaked password affected all three services.
# The units now run as bughunt-api, bughunt-staff and bughunt-worker (see
# deploy/systemd/*.service, directive User=/Group=), and this script creates
# exactly those identities. Run it ONCE as root before installing the units;
# it is idempotent and safe to re-run (existing users/groups are kept, env
# files are created only when missing, ownership and modes are re-asserted).
#
# Layout it creates:
#   group bughunt-data                    shared artifacts group
#   user  bughunt-api                     participant API unit identity
#   user  bughunt-staff                   staff/admin API unit identity
#   user  bughunt-worker                  evaluator worker unit identity
#     (each: system account, home /nonexistent, shell /usr/sbin/nologin, own
#      primary group of the same name, member of bughunt-data)
#   /etc/bughunt             root:root     0750   env-file directory
#   /etc/bughunt/*.env       root:root     0600   per-service templates
#   /opt/bughunt/data        root:bughunt-data 2770 (setgid + group-writable)
#
# Env files stay root:root 0600 BY DESIGN: systemd reads EnvironmentFile= as
# the manager (root, before dropping to the service user), so the service
# identities never need read access to them. A compromised service process
# cannot read its own env file back off disk, and no other user can read
# anyone's.
#
# The data directory is a single shared volume with group-only sharing:
# the participant API writes artifacts (Levels 3-4 uploads), the worker reads
# and deletes them (artifact_lifecycle), the staff API downloads them. The
# setgid bit keeps every new file and subdirectory group-owned by
# bughunt-data regardless of which service user created it, and the units'
# UMask=0027 makes those files group-readable but world-closed. Finer
# per-service subdirectories can be carved out later if a deployment wants
# upload and download paths separated; the units only require that the group
# model above keeps working.
#
# Usage: sudo bash deploy/systemd/setup-service-users.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "setup-service-users.sh: must run as root (try: sudo bash deploy/systemd/setup-service-users.sh)" >&2
  exit 1
fi

SERVICE_USERS=(bughunt-api bughunt-staff bughunt-worker)
ENV_DIR=/etc/bughunt
DATA_DIR=/opt/bughunt/data

ensure_group() {
  local group="$1"
  if getent group "$group" >/dev/null; then
    echo "  group ${group}: already present"
  else
    groupadd --system "$group"
    echo "  group ${group}: created (system group)"
  fi
}

ensure_user() {
  local user="$1"
  if id "$user" >/dev/null 2>&1; then
    echo "  user ${user}: already present"
  else
    # --user-group: own primary group of the same name (no shared login
    # group between services); /nonexistent + nologin: never a login
    # identity, only a systemd unit identity.
    useradd --system --user-group --home /nonexistent --shell /usr/sbin/nologin "$user"
    echo "  user ${user}: created (system user, primary group ${user})"
  fi
  # Idempotent: -a (append) never removes the user's other groups.
  usermod --append --groups bughunt-data "$user"
}

write_env_template() {
  local path="$1" header="$2" body="$3"
  if [ -e "$path" ]; then
    echo "  ${path}: already present (left untouched; only modes re-asserted)"
  else
    {
      echo "$header"
      echo "$body"
    } > "$path"
    echo "  ${path}: created (commented template; fill in real values)"
  fi
  # Re-assert on every run: the whole point of these files is root-only.
  chown root:root "$path"
  chmod 0600 "$path"
}

echo "Bug Hunt CTF service-identity bootstrap"
echo "1/4 groups and users"
ensure_group bughunt-data
for user in "${SERVICE_USERS[@]}"; do
  ensure_user "$user"
done

echo "2/4 env-file directory ${ENV_DIR}"
# 0750 root:root: root manages the files; group/other get nothing. The
# service users never read these files directly (systemd injects them).
install -d -m 0750 -o root -g root "$ENV_DIR"

echo "3/4 env-file templates (created only when missing, root:root 0600)"
# Variable NAMES only, all commented out: no secret value ever lands in this
# script or in a template. Each list matches its unit's EnvironmentFile
# comment exactly (deploy/systemd/*.service).
write_env_template \
  "${ENV_DIR}/bughunt.env" \
  "# Bug Hunt CTF participant API env file (bughunt-api.service).
# The participant app FAILS CLOSED at startup if any GT-flavored variable
# is present; add nothing beyond this list (PR #71 review, D-005).
# Fill in real values, then keep the file root-only (0600); systemd injects
# it into the participant process at start." \
  "# DATABASE_URL_APP=postgresql+psycopg://app_api:PASSWORD@127.0.0.1:5432/bughunt
# JWT_SECRET=participant-portal token root, 32+ random bytes
# VERIFICATION_SECRET=receipt/flag/audit-chain key root, 32+ random bytes (required in production)
# ENVIRONMENT=production
# PROFILE=d1-free-vm
# FRONTEND_ORIGIN=https://PUBLIC-ORIGIN-PLACEHOLDER
# STAFF_PORTAL_URL=https://ADMIN-ORIGIN-PLACEHOLDER"

write_env_template \
  "${ENV_DIR}/bughunt-staff.env" \
  "# Bug Hunt CTF staff/admin API env file (bughunt-staff-api.service).
# The staff portal signs its tokens with JWT_SECRET_STAFF ONLY; the
# participant-portal token root is deliberately NOT part of this file
# (PR #71 review F2, D-005 resolved)." \
  "# DATABASE_URL_APP=postgresql+psycopg://admin_api:PASSWORD@127.0.0.1:5432/bughunt
# DATABASE_URL_GT=postgresql+psycopg://gt_author:PASSWORD@127.0.0.1:5432/bughunt
# JWT_SECRET_STAFF=staff-portal token root, 32+ random bytes (required in production)
# VERIFICATION_SECRET=receipt/flag/audit-chain key root, 32+ random bytes (required in production)
# ENVIRONMENT=production
# PROFILE=d1-free-vm
# FRONTEND_ORIGIN=https://ADMIN-ORIGIN-PLACEHOLDER
# PARTICIPANT_PORTAL_URL=https://PUBLIC-ORIGIN-PLACEHOLDER"

write_env_template \
  "${ENV_DIR}/bughunt-worker.env" \
  "# Bug Hunt CTF evaluator worker env file (bughunt-worker.service).
# The worker MINTS verifiable receipts, so it carries the verification root
# (VERIFICATION_SECRET) and NO token-signing root of any portal (D-005
# resolved). Identity pinning in evaluator_worker.py refuses any other role
# pair at boot." \
  "# DATABASE_URL_APP=postgresql+psycopg://evaluator_app:PASSWORD@127.0.0.1:5432/bughunt
# DATABASE_URL_GT=postgresql+psycopg://gt_reader:PASSWORD@127.0.0.1:5432/bughunt
# VERIFICATION_SECRET=receipt/flag/audit-chain key root, 32+ random bytes (required in production)
# ENVIRONMENT=production"

echo "4/4 shared data directory ${DATA_DIR}"
# 2770 root:bughunt-data: setgid keeps the group on everything created
# inside; group-writable so all three service users can use the store;
# world-closed. install -d re-asserts owner/mode on re-runs.
install -d -m 2770 -o root -g bughunt-data "$DATA_DIR"
echo "  ${DATA_DIR}: root:bughunt-data 2770 (setgid)"

echo
echo "Bootstrap complete. Next steps:"
echo "  1. Install the units and reload systemd:"
echo "       sudo cp deploy/systemd/bughunt-api.service deploy/systemd/bughunt-staff-api.service \\"
echo "              deploy/systemd/bughunt-worker.service /etc/systemd/system/"
echo "       sudo systemctl daemon-reload"
echo "  2. Edit the three env files under ${ENV_DIR}/ (fill in real DSNs and"
echo "     secrets; the files currently hold commented templates only)."
echo "  3. Start and enable the services:"
echo "       sudo systemctl enable --now bughunt-api bughunt-staff-api bughunt-worker"
echo "  4. Install the nftables staff-API isolation ruleset (decision D-003):"
echo "       sudo nft -f deploy/firewall/staff-api-isolation.nft"
echo "     See deploy/firewall/README.md for persistence and verification."
