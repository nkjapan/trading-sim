#!/usr/bin/env bash
# Fallback: launch an ALWAYS-AVAILABLE AMD E2.1.Micro (1 OCPU / 1GB) Always-Free VM.
# Reuses the network created by oci-provision.sh. Run inside OCI Cloud Shell.
set -euo pipefail

SSH_PUB='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIByQsvyheDa9FqOvRhDir9OmFOdmk9FA2fJnNp65bein trading-sim-oracle'
C="${OCI_TENANCY:?Run inside OCI Cloud Shell}"
echo ">> Compartment: $C"

echo ">> Reusing subnet trading-sim-subnet..."
SUBNET=$(oci network subnet list -c "$C" --all --query "data[?\"display-name\"=='trading-sim-subnet'].id | [0]" --raw-output)
[ -z "$SUBNET" -o "$SUBNET" = "null" ] && { echo "!! subnet not found - run oci-provision.sh first"; exit 1; }
echo "   subnet=$SUBNET"

echo ">> Finding Ubuntu 24.04 x86 image..."
IMAGE=$(oci compute image list -c "$C" --operating-system "Canonical Ubuntu" \
  --operating-system-version "24.04" --shape "VM.Standard.E2.1.Micro" \
  --sort-by TIMECREATED --sort-order DESC --query 'data[0].id' --raw-output)
echo "   image=$IMAGE"

AD=$(oci iam availability-domain list -c "$C" | jq -r '.data[0].name')
echo "$SSH_PUB" > /tmp/ts_key.pub
echo ">> Launching E2.1.Micro in $AD ..."
INSTANCE=$(oci compute instance launch -c "$C" --availability-domain "$AD" \
  --shape "VM.Standard.E2.1.Micro" --image-id "$IMAGE" --subnet-id "$SUBNET" \
  --assign-public-ip true --display-name trading-sim \
  --ssh-authorized-keys-file /tmp/ts_key.pub \
  --wait-for-state RUNNING --query 'data.id' --raw-output)

IP=$(oci compute instance list-vnics --instance-id "$INSTANCE" --query 'data[0]."public-ip"' --raw-output)
echo "=================================================="
echo " VM READY.  PUBLIC IP: $IP"
echo "=================================================="
