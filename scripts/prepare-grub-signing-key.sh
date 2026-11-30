#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

OUTPUT_DIR="${1:?Usage: prepare-grub-signing-key.sh OUTPUT_DIR}"
PRIVATE_INPUT="${AURA_GRUB_SIGNING_PRIVATE_KEY_ASC:-}"
PUBLIC_INPUT="${AURA_GRUB_SIGNING_PUBLIC_KEY_ASC:-}"
EXPECTED_FINGERPRINT="${AURA_GRUB_SIGNING_FINGERPRINT:-}"
mkdir -p "$OUTPUT_DIR"
chmod 0700 "$OUTPUT_DIR"
GNUPGHOME="$OUTPUT_DIR/gnupg"
mkdir -m 0700 -p "$GNUPGHOME"
export GNUPGHOME

if [[ "${GITHUB_REF:-}" == refs/tags/v* ]]; then
  [[ -n "$PRIVATE_INPUT" && -n "$PUBLIC_INPUT" && -n "$EXPECTED_FINGERPRINT" ]] || {
    echo "error: tagged releases require AURA_GRUB_SIGNING_PRIVATE_KEY_ASC (Secret), AURA_GRUB_SIGNING_PUBLIC_KEY_ASC and AURA_GRUB_SIGNING_FINGERPRINT (Variables)." >&2
    exit 1
  }
  printf '%s\n' "$PRIVATE_INPUT" > "$OUTPUT_DIR/private.asc"
  printf '%s\n' "$PUBLIC_INPUT" > "$OUTPUT_DIR/public.asc"
  gpg --batch --import "$OUTPUT_DIR/public.asc" "$OUTPUT_DIR/private.asc"
  MODE=release-key
else
  # A disposable RSA key lets pull-request CI exercise the exact GRUB
  # signature-enforcement path without exposing the release signing key.
  USER_ID="Aura OS GRUB CI ${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
  gpg --batch --passphrase '' --quick-generate-key "$USER_ID" rsa3072 sign 0
  gpg --batch --armor --export-secret-keys > "$OUTPUT_DIR/private.asc"
  gpg --batch --armor --export > "$OUTPUT_DIR/public.asc"
  MODE=ci-ephemeral
fi

FINGERPRINT="$(gpg --batch --with-colons --list-secret-keys |
  awk -F: '$1 == "fpr" { print toupper($10); exit }')"
[[ "$FINGERPRINT" =~ ^[A-F0-9]{40}$ ]] || {
  echo "error: GRUB signing key fingerprint is invalid." >&2
  exit 1
}
PUBLIC_FINGERPRINT="$(gpg --batch --with-colons --import-options show-only --import "$OUTPUT_DIR/public.asc" 2>/dev/null |
  awk -F: '$1 == "fpr" { print toupper($10); exit }')"
[[ "$PUBLIC_FINGERPRINT" == "$FINGERPRINT" ]] || {
  echo "error: GRUB signing public and private keys do not match." >&2
  exit 1
}
if [[ "$MODE" == "release-key" ]]; then
  NORMALIZED_EXPECTED="$(tr -d ':[:space:]' <<< "$EXPECTED_FINGERPRINT" | tr '[:lower:]' '[:upper:]')"
  [[ "$NORMALIZED_EXPECTED" == "$FINGERPRINT" ]] || {
    echo "error: GRUB signing key fingerprint does not match AURA_GRUB_SIGNING_FINGERPRINT." >&2
    exit 1
  }
fi

# GRUB's PGP verifier supports RSA/DSA keys. Keep this key RSA and at least
# 2048 bits so every supported GRUB target can consume the same public key.
KEY_INFO="$(gpg --batch --with-colons --list-keys "$FINGERPRINT")"
grep -Eq '^pub:[^:]*:3072:(1|3):' <<< "$KEY_INFO" || {
  echo "error: GRUB signing key must be an RSA-3072 OpenPGP key." >&2
  exit 1
}
gpg --batch --export "$FINGERPRINT" > "$OUTPUT_DIR/grub-trusted-key.gpg"
[[ -s "$OUTPUT_DIR/grub-trusted-key.gpg" ]] || {
  echo "error: could not export the GRUB trusted public key." >&2
  exit 1
}
chmod 0600 "$OUTPUT_DIR/private.asc"
chmod 0644 "$OUTPUT_DIR/public.asc" "$OUTPUT_DIR/grub-trusted-key.gpg"

# Fail during key preparation, not halfway through the multi-architecture build,
# if a release secret was imported but its private key cannot sign in batch mode.
printf '%s\n' 'Aura GRUB signing identity self-check' > "$OUTPUT_DIR/key-self-check.txt"
gpg --batch --yes --local-user "$FINGERPRINT" \
  --detach-sign --output "$OUTPUT_DIR/key-self-check.txt.sig" \
  "$OUTPUT_DIR/key-self-check.txt"
gpgv --keyring "$OUTPUT_DIR/grub-trusted-key.gpg" \
  "$OUTPUT_DIR/key-self-check.txt.sig" "$OUTPUT_DIR/key-self-check.txt" >/dev/null
rm -f "$OUTPUT_DIR/key-self-check.txt" "$OUTPUT_DIR/key-self-check.txt.sig"

if [[ -n "${GITHUB_ENV:-}" ]]; then
  {
    printf 'AURA_GRUB_SIGNING_GNUPGHOME=%s\n' "$GNUPGHOME"
    printf 'AURA_GRUB_SIGNING_KEY_ID=%s\n' "$FINGERPRINT"
    printf 'AURA_GRUB_PUBLIC_KEY_FILE=%s\n' "$OUTPUT_DIR/grub-trusted-key.gpg"
    printf 'AURA_GRUB_SIGNING_MODE=%s\n' "$MODE"
    printf 'AURA_GRUB_SIGNING_FINGERPRINT=%s\n' "$FINGERPRINT"
  } >> "$GITHUB_ENV"
fi
printf 'Prepared GRUB signature identity (%s, fingerprint %s).\n' "$MODE" "$FINGERPRINT"
