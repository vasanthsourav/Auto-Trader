#!/bin/sh
# Install a pre-commit hook that refuses commits containing secrets.
set -e
cd "$(git rev-parse --show-toplevel)"
cat > .git/hooks/pre-commit <<'HOOK'
#!/bin/sh
files=$(git diff --cached --name-only --diff-filter=ACM)
[ -z "$files" ] && exit 0
# shellcheck disable=SC2086
python3 ops/scan_secrets.py $files || {
  echo "pre-commit: possible secret staged — remove it, or mark a deliberate placeholder with '# scan-secrets: ignore'"
  exit 1
}
HOOK
chmod +x .git/hooks/pre-commit
echo "pre-commit secret scan installed"
