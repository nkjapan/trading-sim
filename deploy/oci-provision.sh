#!/usr/bin/env bash
# Oracle A1 Always Free VM provisioner — run inside OCI Cloud Shell (pre-authenticated).
# Creates VCN+subnet(+SSH ingress) and launches an Ubuntu 24.04 A1.Flex(2 OCPU/12GB) instance.
set -euo pipefail

SSH_PUB='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIByQsvyheDa9FqOvRhDir9OmFOdmk9FA2fJnNp65bein trading-sim-oracle'
C="${OCI_TENANCY:?Run this inside OCI Cloud Shell (OCI_TENANCY missing)}"
echo ">> Compartment: $C"

echo ">> Finding Ubuntu 24.04 ARM image..."
IMAGE=$(oci compute image list -c "$C" --operating-system "Canonical Ubuntu" \
  --operating-system-version "24.04" --shape "VM.Standard.A1.Flex" \
  --sort-by TIMECREATED --sort-order DESC --query 'data[0].id' --raw-output)
echo "   image=$IMAGE"

echo ">> Creating network (VCN/IG/route/security/subnet)..."
VCN=$(oci network vcn create -c "$C" --cidr-blocks '["10.0.0.0/16"]' --display-name trading-sim-vcn \
  --wait-for-state AVAILABLE --query 'data.id' --raw-output)
IG=$(oci network internet-gateway create -c "$C" --vcn-id "$VCN" --is-enabled true \
  --display-name trading-sim-ig --wait-for-state AVAILABLE --query 'data.id' --raw-output)
RT=$(oci network route-table create -c "$C" --vcn-id "$VCN" --display-name trading-sim-rt \
  --route-rules "[{\"destination\":\"0.0.0.0/0\",\"networkEntityId\":\"$IG\"}]" \
  --wait-for-state AVAILABLE --query 'data.id' --raw-output)
SL=$(oci network security-list create -c "$C" --vcn-id "$VCN" --display-name trading-sim-sl \
  --egress-security-rules '[{"destination":"0.0.0.0/0","protocol":"all","isStateless":false}]' \
  --ingress-security-rules '[{"source":"0.0.0.0/0","protocol":"6","isStateless":false,"tcpOptions":{"destinationPortRange":{"min":22,"max":22}}}]' \
  --wait-for-state AVAILABLE --query 'data.id' --raw-output)
SUBNET=$(oci network subnet create -c "$C" --vcn-id "$VCN" --cidr-block '10.0.1.0/24' \
  --display-name trading-sim-subnet --route-table-id "$RT" --security-list-ids "[\"$SL\"]" \
  --wait-for-state AVAILABLE --query 'data.id' --raw-output)
echo "   subnet=$SUBNET"

echo "$SSH_PUB" > /tmp/ts_key.pub
echo ">> Launching A1.Flex (2 OCPU / 12GB), trying each availability domain..."
INSTANCE=""
for AD in $(oci iam availability-domain list -c "$C" | jq -r '.data[].name'); do
  echo "   trying AD: $AD"
  if INSTANCE=$(oci compute instance launch -c "$C" --availability-domain "$AD" \
      --shape "VM.Standard.A1.Flex" --shape-config '{"ocpus":2,"memoryInGBs":12}' \
      --image-id "$IMAGE" --subnet-id "$SUBNET" --assign-public-ip true \
      --display-name trading-sim --ssh-authorized-keys-file /tmp/ts_key.pub \
      --wait-for-state RUNNING --query 'data.id' --raw-output 2>/tmp/launch_err); then
    echo "   launched in $AD"; break
  else
    echo "   $AD failed: $(tail -1 /tmp/launch_err)"; INSTANCE=""
  fi
done
[ -z "$INSTANCE" ] && { echo "!! All ADs out of A1 capacity. Re-run later (Tokyo A1 is often full)."; exit 1; }

IP=$(oci compute instance list-vnics --instance-id "$INSTANCE" --query 'data[0]."public-ip"' --raw-output)
echo "=================================================="
echo " VM READY.  PUBLIC IP: $IP"
echo "=================================================="
