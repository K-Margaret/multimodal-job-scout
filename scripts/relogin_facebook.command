#!/bin/zsh
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_DIR" || exit 1

if [ -f ".venv/bin/activate" ]; then
  source ".venv/bin/activate"
elif [ -f "../.venv/bin/activate" ]; then
  source "../.venv/bin/activate"
else
  echo "Error: Virtual environment (.venv) not found."
  read -k 1 "?Press any key to close..."
  exit 1
fi

python -m src.main --login
echo ""
echo "Facebook session saved! You can close this window."
read -k 1 "?Press any key to close..."