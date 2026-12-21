#!/usr/bin/env bash
# Startup for the hosted dashboard:
#  1. timetable + the last days of collected data from the public HF dataset
#  2. build the warehouse
#  3. keep collecting in the background so History stays fresh
#  4. serve Streamlit
set -u
cercanias static || echo "static download failed"
cercanias pull --days "${HISTORY_DAYS:-14}" || echo "dataset pull failed"
cercanias build || echo "build finished with failed checks"
cercanias collect --build --flush-every 300 &
exec streamlit run dashboard/app.py --server.port 7860 --server.address 0.0.0.0
