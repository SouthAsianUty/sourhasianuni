#!/bin/bash
# Move to script directory
cd "$(dirname "$0")"

# Read PORT from .env if present, otherwise default to 5050
PORT=$(grep -E '^PORT=' .env | cut -d '=' -f2 | tr -d ' "')
PORT=${PORT:-5050}

echo "============================================================"
echo "  🎓 Starting South Asian University (SAU) Automation Dashboard"
echo "  🌐 Dashboard URL: http://localhost:${PORT}"
echo "============================================================"

# Auto-open browser after 2 seconds
(sleep 2 && open "http://localhost:${PORT}") &

# Run Flask Web App with virtual environment python
./venv/bin/python3 web_app.py
