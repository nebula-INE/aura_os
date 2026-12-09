#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
INPUT_PACKAGES="${1:-}"
OUTPUT_REPOSITORY="${2:-}"
TARGET_ARCH="${3:-}"
PRIVATE_KEY_FILE="${AURA_APT_REPOSITORY_PRIVATE_KEY_FILE:-}"
PUBLIC_KEY_FILE="${AURA_APT_REPOSITORY_PUBLIC_KEY_FILE:-}"
EXPECTED_FINGERPRINT="${AURA_APT_REPOSITORY_FINGERPRINT:-}"
GNUPGHOME_DIR="${AURA_APT_GNUPGHOME:-}"

fail() {
  echo "error: $*" >&2
  exit 1
}

[[ -d "$INPUT_PACKAGES" ]] || fail "candidate package directory is missing: $INPUT_PACKAGES"
[[ -n "$OUTPUT_REPOSITORY" ]] || fail "output repository directory is required"
[[ -s "$PRIVATE_KEY_FILE" ]] || fail "test repository signing private key is missing"
[[ -s "$PUBLIC_KEY_FILE" ]] || fail "test repository public key is missing"
[[ "$EXPECTED_FINGERPRINT" =~ ^[A-Fa-f0-9]{40,64}$ ]] || fail "a pinned test-key fingerprint is required"

case "$TARGET_ARCH" in
  x86_64) DEB_ARCH=amd64 ;;
  aarch64) DEB_ARCH=arm64 ;;
  riscv64) DEB_ARCH=riscv64 ;;
  *) fail "TARGET_ARCH must be x86_64, aarch64, or riscv64" ;;
esac

for cmd in apt-ftparchive dpkg-deb install find sort gzip gpg awk; do
  command -v "$cmd" >/dev/null 2>&1 || fail "required command not found: $cmd"
done

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/aura-kernel-update-repo.XXXXXX")"
if [[ -z "$GNUPGHOME_DIR" ]]; then
  GNUPGHOME_DIR="$WORK_DIR/gnupg"
  mkdir -p "$GNUPGHOME_DIR"
  chmod 0700 "$GNUPGHOME_DIR"
fi
mkdir -p "$GNUPGHOME_DIR"
chmod 0700 "$GNUPGHOME_DIR"
cleanup() {
  rm -f "$GNUPGHOME_DIR"/S.gpg-agent* 2>/dev/null || true
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT HUP INT TERM
PASSPHRASE_FILE="$WORK_DIR/gpg-passphrase"
printf '%s' "${AURA_APT_REPOSITORY_SIGNING_KEY_PASSPHRASE:-}" > "$PASSPHRASE_FILE"
chmod 0600 "$PASSPHRASE_FILE"

public_fingerprint="$(gpg --batch --show-keys --with-colons "$PUBLIC_KEY_FILE" |
  awk -F: '$1 == "fpr" { print toupper($10); exit }')"
[[ -n "$public_fingerprint" ]] || fail "cannot read the test repository public-key fingerprint"
[[ "$public_fingerprint" == "${EXPECTED_FINGERPRINT^^}" ]] ||
  fail "test repository public-key fingerprint does not match"
gpg --homedir "$GNUPGHOME_DIR" --batch --import "$PUBLIC_KEY_FILE" >/dev/null
gpg --homedir "$GNUPGHOME_DIR" --batch --import "$PRIVATE_KEY_FILE" >/dev/null
secret_fingerprint="$(gpg --homedir "$GNUPGHOME_DIR" --batch --with-colons --list-secret-keys |
  awk -F: '$1 == "fpr" { print toupper($10); exit }')"
[[ "$secret_fingerprint" == "$public_fingerprint" ]] ||
  fail "test repository private key does not match the public key"

image_file=""
meta_file=""
count=0
while IFS= read -r -d '' package_file; do
  package_name="$(dpkg-deb -f "$package_file" Package)"
  package_arch="$(dpkg-deb -f "$package_file" Architecture)"
  case "$package_name:$package_arch" in
    aura-kernel-image-*:"$DEB_ARCH")
      [[ -z "$image_file" ]] || fail "more than one candidate kernel image package was supplied"
      image_file="$package_file"
      ;;
    aura-kernel:all)
      [[ -z "$meta_file" ]] || fail "more than one candidate aura-kernel meta package was supplied"
      meta_file="$package_file"
      ;;
    *)
      fail "unexpected package in candidate input: $package_name ($package_arch)"
      ;;
  esac
  count=$((count + 1))
done < <(find "$INPUT_PACKAGES" -maxdepth 1 -type f -name '*.deb' -print0 | sort -z)

[[ "$count" -eq 2 && -n "$image_file" && -n "$meta_file" ]] ||
  fail "expected exactly one architecture image and one aura-kernel meta package; found $count"
IMAGE_NAME="$(dpkg-deb -f "$image_file" Package)"
IMAGE_VERSION="$(dpkg-deb -f "$image_file" Version)"
META_VERSION="$(dpkg-deb -f "$meta_file" Version)"
META_DEPENDS="$(dpkg-deb -f "$meta_file" Depends)"
[[ "$IMAGE_VERSION" == "$META_VERSION" ]] || fail "candidate image and meta package versions differ"
[[ "$IMAGE_NAME" == aura-kernel-image-* ]] || fail "candidate image package name is invalid"
KERNEL_RELEASE="${IMAGE_NAME#aura-kernel-image-}"
[[ "$KERNEL_RELEASE" =~ ^[0-9][A-Za-z0-9.+_~-]*$ ]] || fail "candidate kernel release is unsafe"
[[ "$META_DEPENDS" == *"$IMAGE_NAME (= $IMAGE_VERSION)"* ]] ||
  fail "aura-kernel meta package does not depend on the exact candidate image version"

mkdir -p "$OUTPUT_REPOSITORY/pool/main/$IMAGE_NAME" "$OUTPUT_REPOSITORY/pool/main/aura-kernel"
install -m 0644 "$image_file" \
  "$OUTPUT_REPOSITORY/pool/main/$IMAGE_NAME/${IMAGE_NAME}_${IMAGE_VERSION}_${DEB_ARCH}.deb"
install -m 0644 "$meta_file" \
  "$OUTPUT_REPOSITORY/pool/main/aura-kernel/aura-kernel_${META_VERSION}_all.deb"

INDEX_DIR="$OUTPUT_REPOSITORY/dists/stable/main/binary-$DEB_ARCH"
mkdir -p "$INDEX_DIR"
(
  cd "$OUTPUT_REPOSITORY"
  apt-ftparchive packages pool
) > "$INDEX_DIR/Packages"
[[ -s "$INDEX_DIR/Packages" ]] || fail "candidate package index is empty"
gzip -n -9 -c "$INDEX_DIR/Packages" > "$INDEX_DIR/Packages.gz"

DIST_DIR="$OUTPUT_REPOSITORY/dists/stable"
rm -f "$DIST_DIR/Release" "$DIST_DIR/InRelease" "$DIST_DIR/Release.gpg"
RELEASE_TEMP="$WORK_DIR/Release"
apt-ftparchive \
  -o APT::FTPArchive::Release::Origin="Aura OS" \
  -o APT::FTPArchive::Release::Label="Aura OS Kernel Update Integration Test" \
  -o APT::FTPArchive::Release::Suite="stable" \
  -o APT::FTPArchive::Release::Codename="stable" \
  -o APT::FTPArchive::Release::Architectures="$DEB_ARCH" \
  -o APT::FTPArchive::Release::Components="main" \
  -o APT::FTPArchive::Release::Description="Disposable signed Aura OS kernel update test repository" \
  release "$DIST_DIR" > "$RELEASE_TEMP"
[[ -s "$RELEASE_TEMP" ]] || fail "apt-ftparchive did not create Release metadata"
install -m 0644 "$RELEASE_TEMP" "$DIST_DIR/Release"

gpg --homedir "$GNUPGHOME_DIR" --batch --yes --pinentry-mode loopback \
  --passphrase-file "$PASSPHRASE_FILE" --local-user "$public_fingerprint" \
  --digest-algo SHA256 --clearsign --output "$DIST_DIR/InRelease" "$DIST_DIR/Release"
gpg --homedir "$GNUPGHOME_DIR" --batch --yes --pinentry-mode loopback \
  --passphrase-file "$PASSPHRASE_FILE" --local-user "$public_fingerprint" \
  --digest-algo SHA256 --armor --detach-sign \
  --output "$DIST_DIR/Release.gpg" "$DIST_DIR/Release"

install -m 0644 "$PUBLIC_KEY_FILE" "$OUTPUT_REPOSITORY/aura-kernel-archive-key.asc"
gpg --batch --yes --dearmor \
  --output "$OUTPUT_REPOSITORY/aura-kernel-archive-keyring.gpg" "$PUBLIC_KEY_FILE"
printf '%s\n' "$public_fingerprint" > "$OUTPUT_REPOSITORY/KEY-FINGERPRINT.txt"
printf '%s\n' "$KERNEL_RELEASE" > "$OUTPUT_REPOSITORY/KERNEL-RELEASE.txt"
printf '%s\n' "$IMAGE_VERSION" > "$OUTPUT_REPOSITORY/KERNEL-PACKAGE-VERSION.txt"
echo "Created signed $DEB_ARCH Aura kernel update test repository."
printf 'Candidate kernel release: %s\n' "$KERNEL_RELEASE"
printf 'Candidate package version: %s\n' "$IMAGE_VERSION"
