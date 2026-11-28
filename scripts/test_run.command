#!/bin/zsh
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_DIR" || exit 1

source .venv/bin/activate || exit 1
python -m src.main --force --limit-groups 2

echo ""
echo "Finished 2-group test run."
read -k 1 "?Press any key to close..."